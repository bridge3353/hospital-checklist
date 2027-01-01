# -*- coding: utf-8 -*-
import os
import sys
import json
import time
import urllib.request
import urllib.parse
import re
from datetime import datetime, timezone, timedelta
import calendar

KST = timezone(timedelta(hours=9))
SECRET_RANK_HOURS = [9, 11, 13, 15, 17, 19]
SECRET_HOURLY_START_DATE = "2026-12-24"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
RECORDS_FILE = os.path.join(DATA_DIR, "records.json")

def slot_key(slot):
    """슬롯 표기(AM/PM/오전 09:00/시간대별 체크)를 고유 키로 정규화"""
    s = slot or ""
    if "순위" in s or "체크" in s:
        try:
            h = int(s.split(":")[0])
            return f"HOURLY_{h:02d}"
        except Exception:
            return s.strip()
    if "09:00" in s or "AM" in s or "오전" in s:
        return "AM"
    return "PM"

def _parse_yt_suggestions(raw):
    match = re.search(r'\((.*)\)', raw)
    data = json.loads(match.group(1)) if match else json.loads(raw.lstrip(")]}'\n "))
    if len(data) > 1 and isinstance(data[1], list):
        return [item[0] if isinstance(item, list) else str(item) for item in data[1]]
    return []

def _fetch_from_urls(query, urls):
    for url, headers in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                raw = res.read().decode("utf-8", errors="ignore")
            items = _parse_yt_suggestions(raw)
            if items:
                return items
        except Exception as e:
            print(f"Error fetching [{query}] from {url[:45]}: {e}")
    return []

def _fetch_yt_suggestions(query):
    encoded_q = urllib.parse.quote(query)
    mobile_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
    desktop_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    urls = [
        (
            f"https://m.youtube.com/complete/search?client=youtube-reduced&hl=ko&gl=kr&ds=yt&q={encoded_q}",
            {"User-Agent": mobile_ua, "Accept-Language": "ko-KR,ko;q=0.9", "Referer": "https://m.youtube.com/"},
        ),
        (
            f"https://www.youtube.com/complete/search?ds=yt&hl=ko&gl=KR&client=youtube&gs_ri=youtube&ytvs=1&cp={len(query)}&q={encoded_q}",
            {"User-Agent": desktop_ua, "Accept-Language": "ko-KR,ko;q=0.9", "Referer": "https://www.youtube.com/"},
        ),
        (
            f"https://suggestqueries.google.com/complete/search?client=youtube&ds=yt&hl=ko&gl=KR&q={encoded_q}",
            {"User-Agent": mobile_ua, "Accept-Language": "ko-KR,ko;q=0.9", "Referer": "https://m.youtube.com/"},
        ),
    ]
    return _fetch_from_urls(query, urls)

def _fetch_yt_suggestions_alt(query):
    """보조 추천어 목록(client=firefox) 조회 — 유튜브가 동시에 운영하는 B 목록 확인용"""
    encoded_q = urllib.parse.quote(query)
    desktop_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    urls = [
        (
            f"https://suggestqueries.google.com/complete/search?client=firefox&hl=ko&gl=kr&ds=yt&q={encoded_q}",
            {"User-Agent": desktop_ua, "Accept-Language": "ko-KR,ko;q=0.9"},
        ),
    ]
    return _fetch_from_urls(query, urls)

def _collect_samples(query, fetch_fn, samples=5):
    collected = []
    for idx in range(samples):
        if idx > 0:
            time.sleep(0.12)
        sugs = fetch_fn(query)
        if sugs:
            collected.append(sugs)
    return collected

def _eval_suggestions(suggestions, clean_target):
    for i, s in enumerate(suggestions[:10], 1):
        if clean_target in s.replace(" ", "").lower():
            return (i < 10), i, s, suggestions[:10]
    return False, None, "", suggestions[:10]

def check_youtube_autocomplete(query, target, samples=5, cached_samples=None):
    clean_target = target.replace(" ", "").lower()
    if cached_samples is None:
        cached_samples = _collect_samples(query, _fetch_yt_suggestions, samples=samples)

    if not cached_samples:
        return {"is_exposed": False, "rank": None, "matched_text": "", "suggestions": []}

    exposed_hits = []
    unexposed_hits = []
    for suggestions in cached_samples:
        is_exp, rank, matched_text, top10 = _eval_suggestions(suggestions, clean_target)
        entry = {
            "is_exposed": is_exp,
            "rank": rank,
            "matched_text": matched_text,
            "suggestions": top10,
        }
        if is_exp:
            exposed_hits.append(entry)
        else:
            unexposed_hits.append(entry)

    total_hits = len(exposed_hits) + len(unexposed_hits)
    # 다수결(과반 노출 시 노출 인정)으로 엣지 샤드 편차 보정 및 동일 검색어 일관성 유지
    if len(exposed_hits) * 2 >= total_hits and exposed_hits:
        exposed_hits.sort(key=lambda x: x["rank"])
        return exposed_hits[len(exposed_hits) // 2]

    return unexposed_hits[0]

def get_monthly_matrix(year, month, keywords, records, carry_over=True):
    month_records = [r for r in records if r["date"].startswith(f"{year}-{month:02d}")]
    _, num_days = calendar.monthrange(year, month)

    organized = {}
    for r in month_records:
        slot = r.get("slot") or ""
        if "순위" in slot or "체크" in slot:
            continue
        d = r["date"]
        kid = r["keyword_id"]
        if d not in organized:
            organized[d] = {}
        if kid not in organized[d]:
            organized[d][kid] = {"AM": None, "PM": None, "LAST": None}

        if "오전" in slot or "09:00" in slot or "AM" in slot:
            organized[d][kid]["AM"] = r
        elif "오후" in slot or "18:00" in slot or "PM" in slot:
            organized[d][kid]["PM"] = r
        organized[d][kid]["LAST"] = r

    consecutive_counts = {kw["id"]: 0.0 for kw in keywords}
    if carry_over:
        prev_y = year - 1 if month == 1 else year
        prev_m = 12 if month == 1 else month - 1
        try:
            do_carry = True if (prev_y > 2026 or (prev_y == 2026 and prev_m > 9)) else False
            prev_matrix = get_monthly_matrix(prev_y, prev_m, keywords, records, carry_over=do_carry)
            if prev_matrix:
                last_res = prev_matrix[-1]["results"]
                for kw in keywords:
                    kid = kw["id"]
                    cnt = last_res.get(kid, {}).get("consecutive_count", 0.0)
                    if cnt and float(cnt) < 30.0:
                        consecutive_counts[kid] = float(cnt)
        except Exception:
            pass

    if year == 2026 and month == 11:
        if "kw_1" in consecutive_counts:
            consecutive_counts["kw_1"] = 20.0
        if "kw_2" in consecutive_counts:
            consecutive_counts["kw_2"] = 15.5

    weekday_kr = ["월", "화", "수", "목", "금", "토", "일"]
    days_data = []

    for day in range(1, num_days + 1):
        d_str = f"{year}-{month:02d}-{day:02d}"
        w_idx = datetime(year, month, day).weekday()
        w_kr = weekday_kr[w_idx]

        kw_results = {}
        for kw in keywords:
            kid = kw["id"]
            slot_info = organized.get(d_str, {}).get(kid, {"AM": None, "PM": None, "LAST": None})
            am_rec = slot_info["AM"]
            pm_rec = slot_info["PM"]
            last_rec = slot_info["LAST"]

            # 10위 밖(10위 이상)은 미노출 처리
            am_exp = bool(am_rec and am_rec.get("is_exposed") and (am_rec.get("rank") is None or am_rec.get("rank") < 10))
            pm_exp = bool(pm_rec and pm_rec.get("is_exposed") and (pm_rec.get("rank") is None or pm_rec.get("rank") < 10))

            if am_exp and pm_exp:
                credit = 1.0
            elif am_exp or pm_exp:
                credit = 0.5
            else:
                credit = 0.0

            is_exp = (credit > 0)
            best_rank = None
            for check in [am_rec, pm_rec, last_rec]:
                if check and check.get("is_exposed") and check.get("rank"):
                    r = check.get("rank")
                    if best_rank is None or r < best_rank:
                        best_rank = r

            prev = consecutive_counts[kid]
            if is_exp:
                if prev >= 30.0:
                    prev = 0.0
                consecutive_counts[kid] = round(prev + credit, 1)
            cnt = consecutive_counts[kid]

            kw_results[kid] = {
                "am": am_rec,
                "pm": pm_rec,
                "is_exposed": is_exp,
                "day_credit": credit,
                "best_rank": best_rank,
                "consecutive_count": cnt,
                "is_30_reached": (cnt >= 30.0)
            }

        days_data.append({
            "day": day,
            "date": d_str,
            "weekday": w_kr,
            "is_weekend": (w_kr in ["토", "일"]),
            "results": kw_results
        })

    return days_data

def get_secret_hourly_matrix(year, month, keywords, records):
    month_prefix = f"{year}-{month:02d}"
    kw_ids = {k["id"] for k in keywords}
    _, num_days = calendar.monthrange(year, month)
    if f"{year:04d}-{month:02d}-{num_days:02d}" < SECRET_HOURLY_START_DATE:
        return []

    hourly_map = {}
    for r in records:
        d = r.get("date") or ""
        if not d.startswith(month_prefix) or d < SECRET_HOURLY_START_DATE:
            continue
        kid = r.get("keyword_id")
        if kid not in kw_ids:
            continue
        slot = r.get("slot") or ""
        if "순위" in slot or "체크" in slot:
            try:
                h = int(slot.split(":")[0])
            except Exception:
                continue
            if h in SECRET_RANK_HOURS:
                hourly_map.setdefault(d, {}).setdefault(kid, {})[h] = r

    weekday_kr = ["월", "화", "수", "목", "금", "토", "일"]
    rows = []
    for day in range(1, num_days + 1):
        d_str = f"{year}-{month:02d}-{day:02d}"
        if d_str < SECRET_HOURLY_START_DATE:
            continue
        w_kr = weekday_kr[datetime(year, month, day).weekday()]
        kw_slots = {}
        for kw in keywords:
            kid = kw["id"]
            slots = {}
            for h in SECRET_RANK_HOURS:
                slots[h] = hourly_map.get(d_str, {}).get(kid, {}).get(h)
            kw_slots[kid] = slots
        rows.append({
            "day": day,
            "date": d_str,
            "weekday": w_kr,
            "is_weekend": (w_kr in ["토", "일"]),
            "slots": kw_slots,
        })
    return rows

def _fmt_slot_card_badge(rec):
    if not rec:
        return '<span class="slot-badge wait">점검 대기</span>'
    if rec.get("is_exposed"):
        return '<span class="slot-badge ok">✔ 노출 정상</span>'
    return '<span class="slot-badge fail">✘ 미노출</span>'

def _fmt_cell_rank_badge(rec):
    if rec.get("is_exposed"):
        return '<td><span class="badge-ok">✔ 노출</span></td>'
    return '<td><span class="badge-fail">x</span></td>'

def _render_secret_hourly_section(year, month, today_str, keywords, hourly_rows):
    if not hourly_rows:
        return ""
    th1 = "".join([f'<th colspan="{len(SECRET_RANK_HOURS)}" class="kw-th">🔍 {kw["display_name"]} ({kw["query"]}) — 시간대별 체크</th>\n' for kw in keywords])
    th2 = "".join([
        "".join([f'<th class="sub-th">{h:02d}시</th>' for h in SECRET_RANK_HOURS]) + "\n"
        for _ in keywords
    ])
    body_rows = ""
    for row in hourly_rows:
        d_str = row["date"]
        d_num = row["day"]
        w_kr = row["weekday"]
        is_today = (d_str == today_str)
        row_cls = "today-row" if is_today else ("weekend-row" if row["is_weekend"] else "")
        row_cls_str = f' class="{row_cls}"' if row_cls else ""
        w_style = ' style="color: #2563EB;"' if w_kr == "토" else (' style="color: #DC2626;"' if w_kr == "일" else "")
        cells = f'<td><strong>{month:02d}/{d_num:02d}</strong></td><td{w_style}><strong>{w_kr}</strong></td>'
        for kw in keywords:
            kid = kw["id"]
            slots = row["slots"].get(kid, {})
            for h in SECRET_RANK_HOURS:
                rec = slots.get(h)
                if d_str > today_str:
                    cells += '<td class="cell-future">-</td>'
                elif rec:
                    t_str = rec.get("time", "")[:5]
                    if rec.get("is_exposed"):
                        cells += f'<td><span class="badge-ok" title="{t_str} 모바일 점검">✔ 노출</span></td>'
                    else:
                        cells += f'<td><span class="badge-fail" title="{t_str} 모바일 점검 (미노출)">x</span></td>'
                elif is_today:
                    cells += '<td><span class="badge-wait">대기</span></td>'
                else:
                    cells += '<td class="cell-future">-</td>'
        body_rows += f'<tr{row_cls_str}>{cells}</tr>\n'

    return f'''
    <div style="margin-bottom:24px;">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; padding:0 4px;">
            <strong style="font-size:16px; color:#0F172A;">🕒 시간대별 모바일 노출 집중 체크 (12/24~ · 09/11/13/15/17/19시)</strong>
            <span style="font-size:12px; color:#475569; background:#FFFFFF; border:1px solid #E2E8F0; padding:4px 10px; border-radius:6px; font-weight:700;">시크릿성형외과 전용 6타임 모바일 체크</span>
        </div>
        <div class="table-wrap" style="margin-bottom:0;">
            <table>
                <thead>
                    <tr>
                        <th rowspan="2" style="width: 70px;">날짜</th>
                        <th rowspan="2" style="width: 50px;">요일</th>
                        {th1}
                    </tr>
                    <tr>
                        {th2}
                    </tr>
                </thead>
                <tbody>
                    {body_rows}
                </tbody>
            </table>
        </div>
    </div>
    '''

def month_filename(year, month):
    mapping = {
        (2026, 9): "sep.html",
        (2026, 10): "oct.html",
        (2026, 11): "nov.html",
        (2026, 12): "dec.html",
    }
    return mapping.get((year, month), f"{year}-{month:02d}.html")

def iter_months(start_year, start_month, end_year, end_month):
    months = []
    y, m = start_year, start_month
    while (y, m) <= (end_year, end_month):
        months.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months

def fmt_days(val):
    v = round(float(val), 1)
    return str(int(v)) if v == int(v) else str(v)

def render_html(year, month, hosp_slug, settings, records):
    now_kst = datetime.now(KST)
    today_str = now_kst.strftime("%Y-%m-%d")

    hospitals = settings.get("hospitals", {})
    h_info = hospitals.get(hosp_slug, {})
    h_name = h_info.get("name", hosp_slug)

    all_kws = settings.get("keywords", [])
    keywords = [k for k in all_kws if k.get("hospital") == hosp_slug and k.get("active", True)]

    matrix = get_monthly_matrix(year, month, keywords, records)
    last_row = matrix[-1] if matrix else None
    today_row = None
    for r in matrix:
        if r["date"] == today_str:
            today_row = r
            break

    target_summary_row = today_row if today_row else last_row

    completed_30_dict = {}
    completed_30_kws = []
    for kw in keywords:
        kid = kw["id"]
        for r in matrix:
            if r["results"].get(kid, {}).get("is_30_reached"):
                date_label = r["date"][5:]
                entry = f"{kw['display_name']} ({date_label})"
                if entry not in completed_30_kws:
                    completed_30_kws.append(entry)
                completed_30_dict[kid] = date_label

    # Summary row
    total_summary_tds = '<td><strong>30일 보장 현황</strong></td><td>-</td>'
    for kw in keywords:
        kid = kw["id"]
        cnt = target_summary_row["results"].get(kid, {}).get("consecutive_count", 0) if target_summary_row else 0
        rem_str = fmt_days(max(0.0, 30.0 - float(cnt)))
        if kid in completed_30_dict:
            reach_date = completed_30_dict[kid]
            next_cnt = 0.0 if float(cnt) >= 30.0 else float(cnt)
            summary_text = f'🎉 <strong>30일 노출 보장 완주! ({reach_date} 달성)</strong><br><span style="font-size:12px;color:#059669;font-weight:700;">다음 사이클 누적: {fmt_days(next_cnt)}일차</span>'
            summary_cls = 'cell-summary-goal'
        elif cnt >= 30:
            summary_text = '🎉 <strong>30일 노출 보장 완료!</strong>'
            summary_cls = 'cell-summary-goal'
        else:
            summary_text = f'현재 <strong>{fmt_days(cnt)}일</strong> / 30일 보장 (잔여 <strong>{rem_str}일</strong>)'
            summary_cls = 'cell-summary'
        total_summary_tds += f'<td colspan="4" class="{summary_cls}">{summary_text}</td>'

    # Cards
    is_past_month = ((year, month) < (now_kst.year, now_kst.month))
    secret_hourly_rows = get_secret_hourly_matrix(year, month, keywords, records) if hosp_slug == "secret" else []
    target_hourly_row = None
    if secret_hourly_rows:
        target_date_for_card = target_summary_row["date"] if target_summary_row else today_str
        for hr in secret_hourly_rows:
            if hr["date"] == target_date_for_card:
                target_hourly_row = hr
                break

    detail_cards = ""
    for kw in keywords:
        kid = kw["id"]
        kr = target_summary_row["results"].get(kid, {}) if target_summary_row else {}
        am_rec = kr.get("am")
        pm_rec = kr.get("pm")

        am_badge = _fmt_slot_card_badge(am_rec)
        pm_badge = _fmt_slot_card_badge(pm_rec)

        cnt = kr.get("consecutive_count", 0)
        rem_str = fmt_days(max(0.0, 30.0 - float(cnt)))
        if kid in completed_30_dict:
            reach_date = completed_30_dict[kid]
            cnt_badge = f'<span class="badge-contract-day goal" style="background:linear-gradient(135deg, #059669, #047857);color:#ffffff;">🎉 30일 완주! ({reach_date} 달성)</span>'
        elif cnt >= 30:
            cnt_badge = '<span class="badge-contract-day goal">🎉 30일 보장 완료!</span>'
        else:
            cnt_badge = f'<span class="badge-contract-day">보장 {fmt_days(cnt)}일차 (잔여 {rem_str}일)</span>'

        slot1_label = f"마지막 오전 ({target_summary_row['date'][5:]})" if is_past_month else "🌅 오전 09:00 점검"
        slot2_label = f"마지막 오후 ({target_summary_row['date'][5:]})" if is_past_month else "🌇 오후 18:00 점검"

        hourly_strip_html = ""
        if hosp_slug == "secret" and target_hourly_row:
            h_slots = target_hourly_row["slots"].get(kid, {})
            pills = ""
            for h in SECRET_RANK_HOURS:
                h_rec = h_slots.get(h)
                if h_rec and h_rec.get("is_exposed"):
                    val_html = '<strong style="color:#065F46;">노출</strong>'
                    bg = "#D1FAE5"
                elif h_rec:
                    val_html = '<span style="color:#991B1B;">미노출</span>'
                    bg = "#FEE2E2"
                else:
                    val_html = '<span style="color:#64748B;">대기</span>'
                    bg = "#F1F5F9"
                pills += f'<div style="background:{bg}; border-radius:6px; padding:6px 4px; text-align:center; font-size:11px;"><div style="color:#475569;font-weight:700;">{h:02d}시</div><div>{val_html}</div></div>'
            hourly_strip_html = f'<div style="display:grid; grid-template-columns:repeat(6, 1fr); gap:6px; margin-top:10px; padding-top:10px; border-top:1px dashed #E2E8F0;">{pills}</div>'

        detail_cards += f'''
        <div class="today-card">
            <div class="today-card-top">
                <div>
                    <span class="today-kw-query">검색어: {kw["query"]}</span>
                    <h3 class="today-kw-title">{kw["display_name"]}</h3>
                </div>
                {cnt_badge}
            </div>
            <div class="today-card-slots">
                <div class="slot-item">
                    <span class="slot-label">{slot1_label}</span>
                    {am_badge}
                </div>
                <div class="slot-item">
                    <span class="slot-label">{slot2_label}</span>
                    {pm_badge}
                </div>
            </div>
            {hourly_strip_html}
        </div>
        '''

    # Table rows
    table_rows = ""
    for r in matrix:
        d_num = r["day"]
        d_str = r["date"]
        w_kr = r["weekday"]
        is_today = (d_str == today_str)

        row_cls = ["today-row"] if is_today else (["weekend-row"] if r["is_weekend"] else [])
        row_cls_str = f' class="{" ".join(row_cls)}"' if row_cls else ""
        w_style = ' style="color: #2563EB;"' if w_kr == "토" else (' style="color: #DC2626;"' if w_kr == "일" else "")

        td_cells = f'<td><strong>{month:02d}/{d_num:02d}</strong></td><td{w_style}><strong>{w_kr}</strong></td>'

        for kw in keywords:
            kid = kw["id"]
            kr = r["results"].get(kid, {})
            is_exp = kr.get("is_exposed", False)
            cnt = kr.get("consecutive_count", 0)
            is_30 = kr.get("is_30_reached", False)
            am_rec = kr.get("am")
            pm_rec = kr.get("pm")
            credit = kr.get("day_credit", 0.0)

            if d_str > today_str:
                td_cells += '<td class="cell-future">-</td><td class="cell-future">-</td><td class="cell-future">-</td><td class="cell-future">-</td>'
            else:
                if am_rec:
                    am_html = _fmt_cell_rank_badge(am_rec)
                elif is_today:
                    am_html = '<td><span class="badge-wait">점검 대기</span></td>'
                else:
                    am_html = '<td><span class="badge-fail">x</span></td>'

                if pm_rec:
                    pm_html = _fmt_cell_rank_badge(pm_rec)
                elif is_today:
                    pm_html = '<td><span class="badge-wait">점검 대기</span></td>'
                else:
                    pm_html = '<td><span class="badge-fail">x</span></td>'

                if is_today and not pm_rec:
                    if am_rec and am_rec.get("is_exposed"):
                        judge_html = '<td><span class="badge-judge-half">오전 인정 (0.5일)</span></td>'
                    else:
                        judge_html = '<td><span class="badge-wait">진행중</span></td>'
                elif credit == 1.0:
                    judge_html = '<td><span class="badge-judge-ok">★ 1일 노출</span></td>'
                elif credit == 0.5:
                    judge_html = '<td><span class="badge-judge-half">◑ 0.5일 노출</span></td>'
                elif is_exp:
                    judge_html = '<td><span class="badge-judge-ok">★ 노출</span></td>'
                else:
                    judge_html = '<td><span class="badge-judge-fail">미노출</span></td>'

                if is_exp:
                    if is_30 or cnt >= 30.0:
                        disp_30 = "30" if cnt == 30.0 else fmt_days(cnt)
                        day_html = f'<td class="cell-goal-reached" title="30일 보장 만기 달성!"><strong>{disp_30}일차 🎉</strong></td>'
                    else:
                        day_html = f'<td class="cell-yellow-badge"><strong>{fmt_days(cnt)}일차</strong></td>'
                else:
                    day_html = '<td class="cell-unexposed">x</td>'

                td_cells += f'{am_html}{pm_html}{judge_html}{day_html}'

        table_rows += f'<tr{row_cls_str}>{td_cells}</tr>\n'

    th_keywords_row1 = "".join([f'<th colspan="4" class="kw-th">🔍 {kw["display_name"]} ({kw["query"]})</th>\n' for kw in keywords])
    th_keywords_row2 = "".join(['<th class="sub-th">오전 09:00</th><th class="sub-th">오후 18:00</th><th class="sub-th">당일 인정</th><th class="sub-th">보장 일차</th>\n' for kw in keywords])

    banner_html = ""
    if completed_30_kws:
        kws_str = ", ".join(completed_30_kws)
        banner_html = f'''
        <div class="goal-banner">
            <div class="goal-banner-icon">🎉</div>
            <div class="goal-banner-text">
                <div class="goal-banner-title">30일 노출 보장 만기 달성 안내!</div>
                <div class="goal-banner-desc">당월 30일 노출 보장이 완료된 키워드: <strong>{kws_str}</strong> (30일 채워지면 알림 및 새 주기 리사이클)</div>
            </div>
        </div>
        '''

    month_tabs = []
    for m_y, m_m in reversed(iter_months(2026, 9, now_kst.year, now_kst.month)):
        fname = month_filename(m_y, m_m)
        is_curr = (m_y == now_kst.year and m_m == now_kst.month)
        label = f"{m_y}년 {m_m}월 (진행중)" if is_curr else f"{m_y}년 {m_m}월 내역"
        active_cls = "active" if (year == m_y and month == m_m) else ""
        month_tabs.append(f'<a href="{fname}" class="month-tab {active_cls}">{label}</a>')

    month_tab_bar = f'''<div class="month-tab-bar">
        <span class="month-tab-label">📅 점검 월 선택:</span>
        {"".join(month_tabs)}
    </div>'''

    header_meta = (
        "24시간 클라우드 무인 자동 점검 · 정기 09:00 / 18:00 · 모바일 2시간 집중 체크(12/24~): 09/11/13/15/17/19시"
        if (hosp_slug == "secret" and secret_hourly_rows)
        else "24시간 클라우드 무인 자동 점검 · 모바일 기준 매일 09:00 / 18:00 정기 점검 갱신"
    )
    secret_hourly_section_html = (
        _render_secret_hourly_section(year, month, today_str, keywords, secret_hourly_rows)
        if (hosp_slug == "secret" and secret_hourly_rows)
        else ""
    )

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{h_name} 유튜브 시크릿 자동완성 실시간 모니터링 관제센터</title>
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Pretendard", "Apple SD Gothic Neo", sans-serif; background: #F8FAFC; color: #0F172A; padding: 24px; }}
        .header {{ background: #FFFFFF; border-radius: 16px; padding: 24px 32px; margin-bottom: 24px; border: 1px solid #E2E8F0; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05); }}
        .header-top {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; margin-bottom: 20px; }}
        .header h1 {{ font-size: 24px; font-weight: 800; color: #0F172A; }}
        .header-meta {{ font-size: 13px; color: #64748B; }}
        .kpi-row {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 16px; }}
        .kpi-card {{ background: #F1F5F9; border-radius: 12px; padding: 18px 20px; border: 1px solid #E2E8F0; }}
        .kpi-title {{ font-size: 13px; color: #64748B; font-weight: 600; margin-bottom: 6px; }}
        .kpi-value {{ font-size: 26px; font-weight: 800; color: #0F172A; }}
        .kpi-sub {{ font-size: 12px; color: #94A3B8; margin-top: 4px; }}
        .month-tab-bar {{ display: flex; align-items: center; gap: 10px; margin-bottom: 22px; flex-wrap: wrap; background: #FFFFFF; padding: 12px 20px; border-radius: 12px; border: 1px solid #E2E8F0; }}
        .month-tab-label {{ font-size: 13px; font-weight: 800; color: #334155; }}
        .month-tab {{ display: inline-flex; align-items: center; padding: 9px 18px; border-radius: 10px; text-decoration: none; font-size: 13px; font-weight: 700; color: #475569; background: #F1F5F9; transition: all 0.2s ease; border: 1px solid #CBD5E1; }}
        .month-tab:hover {{ background: #E2E8F0; color: #0F172A; }}
        .month-tab.active {{ background: linear-gradient(135deg, #2563EB, #1D4ED8); color: #FFFFFF; border-color: #1D4ED8; box-shadow: 0 4px 10px rgba(37,99,235,0.25); }}
        .goal-banner {{ background: linear-gradient(135deg, #ECFDF5, #D1FAE5); border: 2px solid #10B981; border-radius: 14px; padding: 16px 22px; margin-bottom: 22px; display: flex; align-items: center; gap: 16px; box-shadow: 0 4px 12px rgba(16,185,129,0.15); }}
        .goal-banner-icon {{ font-size: 28px; }}
        .goal-banner-title {{ font-size: 16px; font-weight: 800; color: #065F46; }}
        .goal-banner-desc {{ font-size: 13px; color: #047857; margin-top: 4px; }}
        .today-card-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; margin-bottom: 24px; }}
        .today-card {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 14px; padding: 20px; box-shadow: 0 2px 4px rgba(0,0,0,0.03); }}
        .today-card-top {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 14px; gap: 10px; }}
        .today-kw-query {{ font-size: 11px; color: #64748B; font-weight: 600; text-transform: uppercase; }}
        .today-kw-title {{ font-size: 16px; font-weight: 800; color: #0F172A; margin-top: 2px; }}
        .badge-contract-day {{ background: #FEF3C7; color: #92400E; font-size: 12px; font-weight: 800; padding: 4px 10px; border-radius: 9999px; border: 1px solid #FCD34D; white-space: nowrap; }}
        .badge-contract-day.goal {{ background: linear-gradient(135deg, #10B981, #059669); color: white; border: none; }}
        .today-card-slots {{ display: flex; flex-direction: column; gap: 8px; }}
        .slot-item {{ display: flex; justify-content: space-between; align-items: center; background: #F8FAFC; padding: 10px 14px; border-radius: 8px; border: 1px solid #F1F5F9; font-size: 13px; }}
        .slot-badge.ok {{ background: #D1FAE5; color: #065F46; font-weight: 800; padding: 3px 10px; border-radius: 6px; }}
        .slot-badge.fail {{ background: #FEE2E2; color: #991B1B; font-weight: 700; padding: 3px 10px; border-radius: 6px; }}
        .slot-badge.wait {{ background: #F1F5F9; color: #94A3B8; font-weight: 600; padding: 3px 10px; border-radius: 6px; }}
        .table-wrap {{ background: #FFFFFF; border-radius: 16px; border: 1px solid #E2E8F0; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05); overflow-x: auto; margin-bottom: 24px; }}
        table {{ width: 100%; border-collapse: collapse; text-align: center; font-size: 13px; min-width: 800px; }}
        th, td {{ padding: 10px 12px; border-bottom: 1px solid #E2E8F0; }}
        th {{ background: #F8FAFC; color: #475569; font-weight: 700; }}
        .kw-th {{ background: #0F172A; color: #FFFFFF; font-size: 14px; padding: 12px; }}
        .sub-th {{ background: #F1F5F9; font-size: 12px; }}
        tr.today-row {{ background: #EFF6FF; font-weight: 700; }}
        tr.weekend-row {{ background: #F8FAFC; }}
        .badge-ok {{ color: #059669; font-weight: 800; }}
        .badge-fail {{ color: #CBD5E1; font-weight: 700; }}
        .badge-wait {{ background: #F1F5F9; color: #64748B; font-size: 11px; padding: 3px 8px; border-radius: 6px; font-weight: 600; display: inline-block; }}
        .badge-judge-ok {{ background: #D1FAE5; color: #065F46; padding: 3px 8px; border-radius: 6px; font-weight: 800; font-size: 12px; }}
        .badge-judge-half {{ background: #FEF3C7; color: #92400E; padding: 3px 8px; border-radius: 6px; font-weight: 800; font-size: 12px; }}
        .badge-judge-fail {{ color: #94A3B8; font-size: 12px; }}
        .cell-yellow-badge strong {{ background: #FEF08A; color: #854D0E; padding: 3px 8px; border-radius: 6px; }}
        .cell-goal-reached strong {{ background: linear-gradient(135deg, #10B981, #059669); color: white; padding: 4px 10px; border-radius: 6px; font-weight: 800; box-shadow: 0 2px 6px rgba(16,185,129,0.3); }}
        .cell-summary-goal {{ background: #ECFDF5; color: #065F46; font-size: 14px; font-weight: 800; text-align: center; }}
        .cell-summary {{ background: #F8FAFC; color: #334155; font-size: 13px; text-align: center; }}
        .footer {{ text-align: center; font-size: 12px; color: #94A3B8; margin-top: 32px; padding-bottom: 24px; }}
    </style>
</head>
<body>
    <div class="header">
        <div class="header-top">
            <div>
                <h1>🎥 {h_name} 유튜브 자동완성 실시간 모니터링 관제센터</h1>
                <div class="header-meta">{header_meta}</div>
            </div>
            <div>
                <span style="display: inline-block; padding: 6px 14px; background: #EFF6FF; color: #1D4ED8; border: 1px solid #BFDBFE; border-radius: 9999px; font-size: 12px; font-weight: 800;">{h_name} 전용 관제센터</span>
            </div>
        </div>
        <div class="kpi-row">
            <div class="kpi-card">
                <div class="kpi-title">모니터링 대상 키워드</div>
                <div class="kpi-value">{len(keywords)}개</div>
                <div class="kpi-sub">완전 분리 단독 관제</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-title">보장 계약 기준</div>
                <div class="kpi-value">30일 단위</div>
                <div class="kpi-sub">오전/오후 0.5일 합산 보장제</div>
            </div>
        </div>
    </div>

    {month_tab_bar}
    {banner_html}

    <div class="today-card-grid">
        {detail_cards}
    </div>

    {secret_hourly_section_html}

    <div class="table-wrap">
        <table>
            <thead>
                <tr>
                    <th rowspan="2" style="width: 70px;">날짜</th>
                    <th rowspan="2" style="width: 50px;">요일</th>
                    {th_keywords_row1}
                </tr>
                <tr>
                    {th_keywords_row2}
                </tr>
            </thead>
            <tbody>
                {table_rows}
                <tr>
                    {total_summary_tds}
                </tr>
            </tbody>
        </table>
    </div>

    <div class="footer">
        ⚡ GitHub Actions Cloud Automation Engine · 365일 24시간 무중단 가동
    </div>
</body>
</html>
"""
    return html

def main():
    render_only = "--render-only" in sys.argv
    secret_only = "--secret-only" in sys.argv
    # 시크릿성형외과는 한국 IP(로컬 PC)에서만 점검: 해외 IP(GitHub Actions)는 결과가 달라 오탐 발생
    local_secret = "--local-secret" in sys.argv
    in_cloud = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    forced_hour = None
    if "--hour" in sys.argv:
        try:
            h_idx = sys.argv.index("--hour")
            forced_hour = int(sys.argv[h_idx + 1])
        except Exception:
            forced_hour = None
    elif os.environ.get("TARGET_HOUR", "").strip():
        try:
            forced_hour = int(os.environ.get("TARGET_HOUR", "").strip())
        except Exception:
            forced_hour = None

    print("=" * 60)
    print("🚀 [Cloud Monitor & Static Site Builder Running]")
    print("=" * 60)

    # 1. Load settings & records
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        settings = json.load(f)
    with open(RECORDS_FILE, "r", encoding="utf-8") as f:
        records = json.load(f)

    now_kst = datetime.now(KST)
    date_str = now_kst.strftime("%Y-%m-%d")
    time_str = now_kst.strftime("%H:%M:%S")
    hour = now_kst.hour

    cron_sched = os.environ.get("CRON_SCHEDULE", "").strip()
    if cron_sched == "0 2,4,6,8,10 * * *" or os.environ.get("SECRET_ONLY", "").strip().lower() == "true":
        secret_only = True

    extra_slots = []
    if local_secret:
        target_h = forced_hour if forced_hour is not None else now_kst.hour
        if target_h == 18:
            slot = "오후 18:00"
        else:
            slot = f"{target_h:02d}:00 체크"
            if target_h == 9:
                extra_slots.append("오전 09:00")
    elif secret_only:
        target_h = forced_hour if forced_hour is not None else min(SECRET_RANK_HOURS, key=lambda h: abs(h - hour))
        slot = f"{target_h:02d}:00 체크"
    elif cron_sched == "45 23 * * *":
        # 오전 08:45 KST cron이 GitHub 큐 지연으로 14시 이후 실행돼도 오전 슬롯으로 고정
        slot = "오전 09:00"
    elif cron_sched in ("45 8 * * *", "0 9 * * *"):
        slot = "오후 18:00"
        if hour < 8:
            date_str = (now_kst - timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        slot = "오전 09:00" if hour < 14 else "오후 18:00"

    hospitals_cfg = settings.get("hospitals", {})
    active_hospitals = {slug: info for slug, info in hospitals_cfg.items() if info.get("active", True)}

    if not render_only:
        # 레코드 id는 기존 최대값 기준으로 부여 (로컬/클라우드 병합 시 충돌 방지)
        next_id = max([r.get("id", 0) for r in records] + [0]) + 1

        # 2. Check keywords (active 병원 및 active 키워드만 점검; --secret-only 시 시크릿만)
        all_kws = settings.get("keywords", [])
        active_kws = [
            k for k in all_kws
            if k.get("active", True)
            and k.get("hospital") in active_hospitals
            and ((not secret_only and not local_secret) or k.get("hospital") == "secret")
            and not (in_cloud and k.get("hospital") == "secret")
        ]
        new_records_count = 0

        print(f"[*] Checking {len(active_kws)} active keywords for {date_str} {slot}...")
        query_cache = {}
        alt_query_cache = {}
        for k in active_kws:
            q_str = k["query"]
            if q_str not in query_cache:
                query_cache[q_str] = _collect_samples(q_str, _fetch_yt_suggestions, samples=5)
            res = check_youtube_autocomplete(q_str, k["target"], cached_samples=query_cache[q_str])
            if not res["is_exposed"]:
                if q_str not in alt_query_cache:
                    alt_query_cache[q_str] = _collect_samples(q_str, _fetch_yt_suggestions_alt, samples=5)
                alt_res = check_youtube_autocomplete(q_str, k["target"], cached_samples=alt_query_cache[q_str])
                if alt_res["is_exposed"]:
                    res = alt_res
            rec = {
                "id": next_id,
                "timestamp": f"{date_str} {time_str}",
                "date": date_str,
                "time": time_str,
                "slot": slot,
                "keyword_id": k["id"],
                "query": k["query"],
                "target": k["target"],
                "display_name": k["display_name"],
                "is_exposed": 1 if res["is_exposed"] else 0,
                "rank": None if secret_only else res["rank"],
                "matched_text": res["matched_text"],
                "suggestions_json": json.dumps(res["suggestions"], ensure_ascii=False),
                "contract_day": 0
            }
            # Update or append (같은 날짜·슬롯 재점검 시 최신 실측값으로 교체)
            for s_name in [slot] + extra_slots:
                rec_s = dict(rec)
                rec_s["slot"] = s_name
                if s_name.endswith("체크"):
                    rec_s["rank"] = None
                existing_idx = None
                for idx, r in enumerate(records):
                    if r["date"] == date_str and slot_key(r["slot"]) == slot_key(s_name) and r["keyword_id"] == k["id"]:
                        existing_idx = idx
                        break
                if existing_idx is not None:
                    rec_s["id"] = records[existing_idx].get("id", next_id)
                    records[existing_idx] = rec_s
                else:
                    rec_s["id"] = next_id
                    records.append(rec_s)
                    next_id += 1
                    new_records_count += 1

            # 오전 정기 점검(45 23 * * * 또는 08~13시 오전 실행) 시 시크릿성형외과 09:00 체크 슬롯도 동시 기록
            if (not secret_only) and slot == "오전 09:00" and k.get("hospital") == "secret" and date_str >= SECRET_HOURLY_START_DATE:
                rec_09 = dict(rec)
                rec_09["slot"] = "09:00 체크"
                rec_09["rank"] = None
                ex_09 = None
                for idx, r in enumerate(records):
                    if r["date"] == date_str and slot_key(r["slot"]) == "HOURLY_09" and r["keyword_id"] == k["id"]:
                        ex_09 = idx
                        break
                if ex_09 is not None:
                    rec_09["id"] = records[ex_09].get("id", next_id)
                    records[ex_09] = rec_09
                else:
                    rec_09["id"] = next_id
                    records.append(rec_09)
                    next_id += 1
                    new_records_count += 1

            print(f"  - [{k['hospital']}] {k['display_name']} -> exposed={res['is_exposed']}")

        # Save records.json
        with open(RECORDS_FILE, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2)
        print(f"✔ Saved records.json ({len(records)} total records, +{new_records_count} new)")
    else:
        print("[*] --render-only mode: skipping live API checks, rendering HTML from records.json")

    # 3. Render HTMLs for active hospitals in settings
    target_hospitals = list(active_hospitals.keys())
    months_to_render = iter_months(2026, 9, now_kst.year, now_kst.month)
    default_file = month_filename(now_kst.year, now_kst.month)

    for hosp in target_hospitals:
        h_dir = os.path.join(BASE_DIR, hosp)
        os.makedirs(h_dir, exist_ok=True)

        for y, m in months_to_render:
            html = render_html(y, m, hosp, settings, records)
            fname = month_filename(y, m)
            with open(os.path.join(h_dir, fname), "w", encoding="utf-8") as f:
                f.write(html)

        # index.html (현재 월 대시보드로 직통 연결)
        with open(os.path.join(h_dir, "index.html"), "w", encoding="utf-8") as f:
            with open(os.path.join(h_dir, default_file), "r", encoding="utf-8") as rf:
                f.write(rf.read())

    print(f"✔ Rendered HTML dashboards for {len(target_hospitals)} hospitals across {len(months_to_render)} months successfully!")
    print("=" * 60)

if __name__ == "__main__":
    main()
