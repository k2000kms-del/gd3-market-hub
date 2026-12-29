# -*- coding: utf-8 -*-
"""
cloud_runner.py
---------------
PC가 꺼져 있어도 GitHub Actions 클라우드 환경에서 매 10분마다 자동 실행되어
1. 시장 데이터 및 10분 단위 일중 수급 수집 (4번 패널 실시간 적재)
2. 텔레그램 장전/장마감 브리핑 및 실시간 매수/매도/손절 신호 감시 푸시
를 100% 무인으로 수행하는 종합 클라우드 오케스트레이터입니다.
"""

import os

try:
    from notifier_fixes import redact_secrets
except Exception:
    def redact_secrets(text) -> str:
        import re as _re
        return _re.sub(r"bot\d{5,}:[A-Za-z0-9_-]{20,}", "bot***", str(text))
import sys
import json
import pandas as pd
from datetime import datetime, timezone, timedelta

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# KST 타임존
KST = timezone(timedelta(hours=9))
now_kst = datetime.now(KST)
now_hm = now_kst.hour * 100 + now_kst.minute
now_weekday = now_kst.weekday()  # 0=월, 4=금, 5=토, 6=일

today_str = now_kst.strftime('%Y%m%d')

print(f"🚀 [Cloud Runner] 실행 시작: {now_kst.strftime('%Y-%m-%d %H:%M:%S')} KST (today={today_str}, hm={now_hm})")

# 1. 텔레그램 환경변수 및 secrets 확인
token = os.environ.get("TELEGRAM_BOT_TOKEN")
chat_id = os.environ.get("TELEGRAM_CHAT_ID")

base_dir = os.path.dirname(os.path.abspath(__file__))
if not token or not chat_id:
    for s_path in [
        os.path.join(base_dir, '.streamlit', 'secrets.toml'),
        os.path.join(base_dir, 'streamlit_app', '.streamlit', 'secrets.toml')
    ]:
        if os.path.exists(s_path):
            try:
                import toml
                s = toml.load(s_path)
                token = token or s.get('TELEGRAM_BOT_TOKEN')
                chat_id = chat_id or s.get('TELEGRAM_CHAT_ID')
            except Exception:
                pass

token = (token or "").strip()
chat_id = str(chat_id or "").strip()

import telegram_notifier as tn

# ── 브리핑 발송 상태 관리 (중복 방지 및 큐 지연 완벽 대응) ──
state_file = os.path.join(base_dir, 'data', 'last_briefing_state.json')
os.makedirs(os.path.dirname(state_file), exist_ok=True)
briefing_state = {}
if os.path.exists(state_file):
    try:
        with open(state_file, 'r', encoding='utf-8') as f:
            briefing_state = json.load(f)
    except Exception:
        briefing_state = {}

def _save_state():
    try:
        with open(state_file, 'w', encoding='utf-8') as f:
            json.dump(briefing_state, f, ensure_ascii=False, indent=2)
    except Exception as err:
        print(f"DEBUG: 상태 파일 저장 실패: {redact_secrets(err)}")

# 1-1. 🇺🇸 [07:00 KST] 미장 마감 리포트 & 데일리 보드 (06:45 ~ 08:00 KST 사이 당일 1회 보장)
last_desk_0700 = briefing_state.get('last_desk_0700_date')
is_0700_time = (now_weekday < 5 and 645 <= now_hm <= 905)
if is_0700_time or '--force-us-closing' in sys.argv:
    if last_desk_0700 != today_str or '--force-us-closing' in sys.argv:
        print(f"🇺🇸 [07:00 미장 마감 리포트] 발송 시도 (today={today_str}, now_hm={now_hm})...")
        try:
            r_0700 = tn.notify_desk_us_closing_0700(token, chat_id)
            print(f"  ✅ [07:00] 미장 마감 브리핑 발송 결과: {r_0700}")
            if r_0700:
                briefing_state['last_desk_0700_date'] = today_str
                _save_state()
        except Exception as e:
            print(f"  ❌ 07:00 미장 마감 브리핑 오류: {redact_secrets(e)}")

# 2. ☀️ 아침 출근 모닝 브리핑 (목표 07:35~07:50, 지연되더라도 08:50 개장 전 당일 1회 보장)
last_morning = briefing_state.get('last_morning_date')
is_morning_time = (now_weekday < 5 and 715 <= now_hm <= 915)
if is_morning_time or '--force-morning' in sys.argv:
    if last_morning != today_str or '--force-morning' in sys.argv:
        print(f"☀️ [장전 모닝 브리핑] 발송 시도 (today={today_str}, now_hm={now_hm})...")
        briefing_state['sent_jumping_codes'] = []  # 당일 점핑 양봉 알림 목록 초기화
        try:
            import requests as req
            h_headers = {'User-Agent': 'Mozilla/5.0'}
            us_idx_lines = []
            sox_chg = 0.0
            nasdaq_chg = 0.0
            
            for sym, name in [('.IXIC', '나스닥 (기술주)'), ('.SOX', '반도체 지수'), ('.INX', 'S&P500'), ('.DJI', '다우존스')]:
                try:
                    r_u = req.get(f'https://api.stock.naver.com/index/{sym}/basic', headers=h_headers, timeout=3)
                    if r_u.status_code == 200:
                        d_u = r_u.json()
                        c_p = d_u.get('closePrice', '-')
                        c_r_str = str(d_u.get('fluctuationsRatio', '0')).replace('%', '').strip()
                        c_r = float(c_r_str)
                        if sym == '.SOX': sox_chg = c_r
                        if sym == '.IXIC': nasdaq_chg = c_r
                        sign = "▲+" if c_r >= 0 else "▼"
                        us_idx_lines.append(f"├ <b>{name}</b>: {c_p} ({sign}{c_r:.2f}%)")
                except Exception:
                    pass

            us_stk_lines = []
            nvda_chg = 0.0
            tsla_chg = 0.0
            for sym, name in [('NVDA.O', '엔비디아'), ('TSLA.O', '테슬라'), ('AAPL.O', '애플'), ('MSFT.O', '마이크로소프트')]:
                try:
                    r_s = req.get(f'https://api.stock.naver.com/stock/{sym}/basic', headers=h_headers, timeout=3)
                    if r_s.status_code == 200:
                        d_s = r_s.json()
                        c_p = d_s.get('closePrice', '-')
                        c_r_str = str(d_s.get('fluctuationsRatio', '0')).replace('%', '').strip()
                        c_r = float(c_r_str)
                        if 'NVDA' in sym: nvda_chg = c_r
                        if 'TSLA' in sym: tsla_chg = c_r
                        sign = "▲+" if c_r >= 0 else "▼"
                        us_stk_lines.append(f"{name} {sign}{c_r:.2f}%")
                except Exception:
                    pass

            # 수집 실패 시 추정 문구를 만들지 않는다(빈 값 → notify 내부에서 자체 수집/줄 생략)
            us_mkt_text = "\n".join(us_idx_lines) if us_idx_lines else ""
            if us_stk_lines:
                stk_joined = ', '.join(us_stk_lines)
                us_mkt_text = (us_mkt_text + "\n" if us_mkt_text else "") + f"└ <b>주요 종목</b>: {stk_joined}"

            # 2. 야간선물 & 환율 & MSCI EWY 실시간 선행 지표 연동
            try:
                lead_text = tn.fetch_realtime_lead_indicators()
            except Exception:
                lead_text = ""

            kr_beneficiaries = []
            kr_cautions = []
            if sox_chg > 0.3 or nvda_chg > 0.5:
                kr_beneficiaries.append("<b>반도체·AI</b> (엔비디아/반도체 지수 강세 ➔ SK하이닉스·삼성전자 갭상승 압력)")
            else:
                kr_cautions.append("<b>반도체 대형주</b> (미 반도체 조정에 따른 외국인 차익 매물 경계)")

            if tsla_chg > 1.5:
                kr_beneficiaries.append(f"<b>2차전지·전기차</b> (테슬라 +{tsla_chg:.1f}% 급등 연동 반등 탄력 기대)")
            elif tsla_chg < -1.5:
                kr_cautions.append("<b>2차전지·배터리</b> (테슬라 약세로 단기 투심 위축)")

            if nasdaq_chg > 0.5:
                kr_open_forecast = "미 증시 강세 구간 → <b>갭상승 추격 금지, 09:30 눌림 확인</b>"
            elif nasdaq_chg < -0.5:
                kr_open_forecast = "미 증시 기술주 약세 구간 → <b>시초가 투매 동참 금지, 지지 확인</b>"
            else:
                kr_open_forecast = "미 증시 혼조 구간 → <b>방향 확인 전 진입 자제, 주도주만</b>"

            kr_sec_text = (
                f"🔺 <b>상대 강세 후보</b>: {', '.join(kr_beneficiaries) if kr_beneficiaries else '판정 데이터 없음'}\n"
                f"🔻 <b>상대 약세 후보</b>: {', '.join(kr_cautions) if kr_cautions else '판정 데이터 없음'}\n"
                f"🧭 <b>출발 대응</b>: {kr_open_forecast}"
            )

            cal_text = ""

            # ── [트레이딩스핀 & 엘리트강사] 유튜브/정치/잡음 100% 필터링 장전 핵심 업황&증시 종합 인텔리전스 ──
            expert_intel_text = ""
            try:
                expert_intel_text = tn.fetch_channel_intelligence_briefing()
            except Exception as _ie:
                print(f"DEBUG: fetch_channel_intelligence_briefing error: {_ie}")

            res = tn.notify_morning_briefing(
                token=token, chat_id=chat_id,
                us_market_text=us_mkt_text,
                lead_indicators_text=lead_text,
                kr_impact_text=kr_sec_text,
                calendar_text=cal_text,
                portfolio_morning_text="",
                support_levels_text="",
                expert_summary_text=expert_intel_text
            )
            print(f"  ✅ 초고도화 직관적 장전 브리핑 발송 결과: {res}")
            if res:
                briefing_state['last_morning_date'] = today_str
                _save_state()
                print(f"  💾 모닝 브리핑 성공 상태 저장 완료 ({today_str})")
            else:
                print(f"  ⚠️ 모닝 브리핑 발송 실패(res=False) — 다음 5분 크론에서 재시도 대기")
        except Exception as e:
            print(f"  ❌ 장전 브리핑 오류: {redact_secrets(e)}")

# 2-1. 🇰🇷 [09:32 KST] 국장 개장 확인 (깃허브 크론 지연 대비 넓은 허용 구간)
last_desk_0932 = briefing_state.get('last_desk_0932_date')
is_0932_time = (now_weekday < 5 and 925 <= now_hm <= 1015)
if is_0932_time or '--force-kr-open' in sys.argv:
    if last_desk_0932 != today_str or '--force-kr-open' in sys.argv:
        print(f"🇰🇷 [09:32 국장 개장] 발송 시도 (today={today_str}, now_hm={now_hm})...")
        try:
            r_0932 = tn.notify_desk_kr_opening_0932(token, chat_id)
            print(f"  ✅ [09:32] 국장 개장 브리핑 발송 결과: {r_0932}")
            if r_0932:
                briefing_state['last_desk_0932_date'] = today_str
                _save_state()
        except Exception as e:
            print(f"  ❌ 09:32 국장 개장 브리핑 오류: {redact_secrets(e)}")

# 2-2. 🇰🇷 [10:20 KST] KR TOP 5 (수급·거래대금 상위)
last_desk_1020 = briefing_state.get('last_desk_1020_date')
is_1020_time = (now_weekday < 5 and 1015 <= now_hm <= 1150)
if is_1020_time or '--force-kr-top5' in sys.argv:
    if last_desk_1020 != today_str or '--force-kr-top5' in sys.argv:
        print(f"🇰🇷 [10:20 KR TOP5] 발송 시도 (today={today_str}, now_hm={now_hm})...")
        try:
            r_1020 = tn.notify_desk_kr_top5_1020(token, chat_id)
            print(f"  ✅ [10:20] KR TOP5 브리핑 발송 결과: {r_1020}")
            if r_1020:
                briefing_state['last_desk_1020_date'] = today_str
                _save_state()
        except Exception as e:
            print(f"  ❌ 10:20 KR TOP5 브리핑 오류: {redact_secrets(e)}")

# 2-3. 🇰🇷 [12:00 KST] 국장 오후 점검
last_desk_1200 = briefing_state.get('last_desk_1200_date')
is_1200_time = (now_weekday < 5 and 1150 <= now_hm <= 1400)
if is_1200_time or '--force-kr-midday' in sys.argv:
    if last_desk_1200 != today_str or '--force-kr-midday' in sys.argv:
        print(f"🇰🇷 [12:00 국장 오후] 발송 시도 (today={today_str}, now_hm={now_hm})...")
        try:
            r_1200 = tn.notify_desk_kr_midday_1200(token, chat_id)
            print(f"  ✅ [12:00] 국장 오후 브리핑 발송 결과: {r_1200}")
            if r_1200:
                briefing_state['last_desk_1200_date'] = today_str
                _save_state()
        except Exception as e:
            print(f"  ❌ 12:00 국장 오후 브리핑 오류: {redact_secrets(e)}")

# 3. 장마감 브리핑 (15:20 ~ 17:30 KST 사이 당일 최초 1회 발송, 야간 지연 실행 시 오발송 원천 차단)
last_closing = briefing_state.get('last_closing_date')
is_closing_time = (now_weekday < 5 and 1520 <= now_hm <= 1800)
if is_closing_time or '--force-closing' in sys.argv:
    if last_closing != today_str or '--force-closing' in sys.argv:
        print(f"🌙 [장마감 결산 브리핑] 발송 시도 (today={today_str}, now_hm={now_hm})...")
        try:
            # 포트폴리오 및 시세 로드하여 총 평가금액/손익 계산
            port_path = os.path.join(base_dir, 'data', 'my_portfolio.json')
            m_path = os.path.join(base_dir, 'data', 'df_full_market.csv')
            tot_eval = 0.0
            tot_entry = 0.0
            port_count = 0
            if os.path.exists(port_path):
                with open(port_path, 'r', encoding='utf-8') as f:
                    port_data = json.load(f)
                port_count = len(port_data)
                df_m_tmp = pd.read_csv(m_path) if os.path.exists(m_path) else pd.DataFrame()
                
                for pk, pv in port_data.items():
                    ep = float(pv.get('entry_price', 0))
                    qty = float(pv.get('qty', 0))
                    tot_entry += ep * qty
                    cur_p = ep
                    if not df_m_tmp.empty and 'Code' in df_m_tmp.columns:
                        m_row = df_m_tmp[df_m_tmp['Code'].astype(str).str.zfill(6) == str(pk).zfill(6)]
                        if not m_row.empty:
                            cur_p = float(m_row.iloc[0].get('Close', ep))
                    tot_eval += cur_p * qty

            tot_pnl = tot_eval - tot_entry
            tot_pct = ((tot_eval - tot_entry) / tot_entry * 100) if tot_entry > 0 else 0.0

            # 시장 수급 및 선물/환율 동향 정밀 추출
            sum_path = os.path.join(base_dir, 'data', 'df_market_summary.csv')
            in_path = os.path.join(base_dir, 'data', 'df_supply_intraday.csv')
            mkt_lines = []
            fx_val = None
            if os.path.exists(sum_path):
                df_s_tmp = pd.read_csv(sum_path)
                if not df_s_tmp.empty:
                    for _, row in df_s_tmp.iterrows():
                        name = str(row.iloc[0])
                        idx_val = str(row.get('지수', ''))
                        chg_val = str(row.get('등락률', ''))
                        f_net = tn.format_supply_amount(row.get('외국인(억)'))
                        p_net = tn.format_supply_amount(row.get('개인(억)'))
                        i_net = tn.format_supply_amount(row.get('기관(억)'))
                        if '코스피' in name or '코스닥' in name:
                            mkt_lines.append(f"├ <b>{name}</b>: {idx_val} ({chg_val}) | 외인 <b>{f_net}</b>, 기관 {i_net}, 개인 {p_net}")
                        elif 'USD' in name or '환율' in name:
                            fx_val = f"{idx_val} ({chg_val})"
            if fx_val:
                mkt_lines.append(f"└ <b>원/달러</b>: {fx_val}")
            mkt_text = "\n".join(mkt_lines) if mkt_lines else "코스피/코스닥 정규장 마감 완료"

            # ── [고도화] 장 후반(14:00 이후) 외인 수급 가속도 & 선물 기류 분석 ──
            late_diff = 0
            late_trend_str = "장 후반 외인 수급 데이터 없음"
            fut_impact_str = "내일 08:45 선물 개장 직후 베이시스(선물-현물 스프레드) 방향만 확인"
            if os.path.exists(in_path):
                df_in_tmp = pd.read_csv(in_path)
                if not df_in_tmp.empty and 'Market' in df_in_tmp.columns:
                    df_ks_in = df_in_tmp[df_in_tmp['Market'] == '코스피'].sort_values('Time')
                    if len(df_ks_in) >= 2:
                        df_late = df_ks_in[df_ks_in['Time'] >= '14:00']
                        if not df_late.empty and len(df_late) >= 2:
                            late_diff = int(df_late.iloc[-1]['Foreign_Net']) - int(df_late.iloc[0]['Foreign_Net'])
                        else:
                            late_diff = int(df_ks_in.iloc[-1]['Foreign_Net']) - int(df_ks_in.iloc[0]['Foreign_Net'])
                        
                        if late_diff > 500:
                            late_trend_str = f"🚀 <b>장 후반 외인 순매수 급증 (+{late_diff:,}억 환매수 유입)</b>"
                            fut_impact_str = "장 마감 직전 외인 숏커버링 유입 → <b>시초가 갭 추격 금지, 09:30 눌림 확인</b>"
                        elif late_diff < -500:
                            late_trend_str = f"⚠️ <b>장 후반 외인 투매 확대 ({late_diff:,}억 추가 출회)</b>"
                            fut_impact_str = "마감 직전 차익 매물 집중 → <b>시초가 투매 동참 금지, 지지 확인 후 대응</b>"
                        else:
                            late_trend_str = f"⚖️ <b>장 후반 외인 수급 중립/관망 ({late_diff:+,}억)</b>"
                            fut_impact_str = "수급 중립 → <b>방향 확인 전 신규 진입 자제</b>"

            fut_text = (
                f"├ <b>장 후반(14:00~15:30) 수급 기류</b>: {late_trend_str}\n"
                f"└ 💡 <b>선물/수급 핵심 시사점</b>: {fut_impact_str}"
            )

            # 주도 섹터 추출 (퀀트풀 실측 강도 + 수급 집중 주도주)
            sec_lines = []
            try:
                _sec_now = tn._compute_sector_strength(3)
                if _sec_now.get('up'):
                    sec_lines.append("🔺 " + " · ".join(f"{n} {tn._fmt_change(v)}" for n, v in _sec_now['up']))
                if _sec_now.get('down'):
                    sec_lines.append("🔻 " + " · ".join(f"{n} {tn._fmt_change(v)}" for n, v in _sec_now['down']))
            except Exception:
                pass
            hd_path = os.path.join(base_dir, 'data', 'df_high_density.csv')
            if os.path.exists(hd_path):
                try:
                    df_hd_tmp = pd.read_csv(hd_path)
                    if not df_hd_tmp.empty and 'Name' in df_hd_tmp.columns:
                        top_lead = df_hd_tmp.head(4)['Name'].tolist()
                        sec_lines.append(f"• 수급 집중: {', '.join(top_lead)}")
                except Exception:
                    pass
            sec_text = "\n".join(sec_lines) if sec_lines else "· 섹터 판정 데이터 없음"

            # (1) 내일 시초가 대응 (확률·갭폭 단정 없이 수급 기준만 제시)
            if late_diff < -500:
                open_forecast = "🔻 <b>[내일 시초가]</b>: <b>장 후반 외인 매도 우위</b> → 갭하락 시 투매 동참 금지"
                open_guide = "   ⏱️ <b>09:00~09:20 [패닉 투매 금지]</b>: 시초가 15분 관망, 전일 저점 지지 + 09:20 이후 외인 선물 순매수 전환 확인 시 대응"
            elif late_diff > 500:
                open_forecast = "🔺 <b>[내일 시초가]</b>: <b>장 후반 외인 매수 우위</b> → 갭상승 시 추격 금지"
                open_guide = "   ⏱️ <b>09:00~09:15 [추격매수 금지]</b>: 갭상승 후 차익 매물 윗꼬리 주의, 보유 수익주 분할 익절"
            else:
                open_forecast = "⚖️ <b>[내일 시초가]</b>: <b>장 후반 외인 수급 중립</b> → 방향 확인 전 진입 자제"
                open_guide = "   ⏱️ <b>09:00~09:15 [방향성 확인]</b>: 08:45 코스피200 선물 베이시스 방향 확인 후 주도주만 압축 공략"

            # (2) 대표님 보유 종목별 핀포인트 맞춤 액션 (08:00과 동일한 비중×손실 우선순위)
            port_action_text = ""
            if os.path.exists(port_path):
                try:
                    port_action_text = tn.build_dynamic_portfolio_morning_guide(
                        port_data, df_m_tmp if df_m_tmp is not None else None, include_header=False
                    )
                except Exception as _pe:
                    print(f"DEBUG: 보유종목 처방전 생성 실패: {_pe}")
            port_action_text = port_action_text or "· 보유 종목 정보 없음"

            strat_text = (
                f"{open_forecast}\n"
                f"{open_guide}\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"🎯 <b>[대표님 보유 종목별 내일 핀포인트 액션]</b>\n"
                f"{port_action_text}\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"⏰ <b>[내일 핵심 매매 타임테이블]</b>\n"
                f"├ <b>08:45</b>: 코스피200 선물 개장 수급 (외인 상방/하방 베팅 확인)\n"
                f"├ <b>09:00~09:15</b>: 시초가 갭 방향 확인 (절대 매매 자제 구간)\n"
                f"└ <b>09:30~10:00</b>: 당일 수급 집중 퀀트 TOP3 압축 공략 & 계좌 비중 조절"
            )

            r1 = tn.notify_closing_briefing(
                token=token, chat_id=chat_id,
                total_eval=tot_eval, total_pnl=tot_pnl, total_pct=tot_pct,
                port_count=port_count,
                market_summary_text=mkt_text,
                foreign_futures_text=fut_text,
                leading_sectors_text=sec_text,
                tomorrow_strategy_text=strat_text
            )
            r2 = False
            q_path = os.path.join(base_dir, 'data', 'df_quant_final.csv')
            if os.path.exists(q_path):
                try:
                    df_q_pick = pd.read_csv(q_path)
                    if not df_q_pick.empty:
                        top1 = df_q_pick.iloc[0]
                        r2 = tn.notify_quant_top_pick(
                            token=token, chat_id=chat_id,
                            ticker=str(int(top1.get('Code', 0)) if pd.notna(top1.get('Code')) else '').zfill(6),
                            name=str(top1.get('Name', '')),
                            score=float(top1.get('Total_Score_Adj', top1.get('Total_Score', 0))),
                            price=float(top1.get('Close', 0)),
                            chg_rate=float(top1.get('ChagesRatio', 0)),
                            force_send=True
                        )
                except Exception as _qe:
                    print(f"DEBUG: 퀀트 추천 발송 에러: {_qe}")
            print(f"  ✅ 프리미엄 장마감 브리핑 및 퀀트 추천 발송 완료 (r1={r1}, r2={r2})")
            if r1 or r2:
                briefing_state['last_closing_date'] = today_str
                _save_state()
                print(f"  💾 마감 브리핑 성공 상태 저장 완료 ({today_str})")
            else:
                print(f"  ⚠️ 마감 브리핑 발송 실패 — 다음 크론에서 재시도 대기")
        except Exception as e:
            print(f"  ❌ 장마감 브리핑 오류: {redact_secrets(e)}")
    else:
        print(f"🌙 오늘({today_str}) 장마감 브리핑은 이미 발송 완료되었습니다.")
elif now_weekday < 5 and now_hm > 1800 and last_closing != today_str:
    print(f"🌙 오늘({today_str}) 장마감 유효 시간대(15:20~18:00) 경과 (now_hm={now_hm}) — 야간 오발송 방지를 위해 마감 브리핑을 자동 스킵합니다.")
    briefing_state['last_closing_date'] = today_str
    _save_state()

# 3-1. 🎯 [17:00~17:33 KST] 국내 증시 마감 요약 & 오늘의 관심 종목 TOP 5
last_desk_1733 = briefing_state.get('last_desk_1733_date')
is_1733_time = (now_weekday < 5 and 1700 <= now_hm <= 1900)
if is_1733_time or '--force-top5' in sys.argv:
    if last_desk_1733 != today_str or '--force-top5' in sys.argv:
        print(f"🎯 [THE DESK 17:00~17:33] 마감 요약 & 관심종목 5 발송 시도...")
        try:
            tn.notify_desk_kr_closing_1700(token, chat_id)
            r_top5 = tn.notify_desk_top5_picks_1733(token, chat_id)
            if r_top5:
                briefing_state['last_desk_1733_date'] = today_str
                _save_state()
                print(f"  💾 17:33 관심종목 브리핑 발송 완료 ({today_str})")
        except Exception as e:
            print(f"  ❌ 17:33 브리핑 오류: {redact_secrets(e)}")

# 3-2. 📋 [18:20 KST] 검증된 조건 해당 종목 (자사주 취득, 임원 매수 공시)
last_desk_1820 = briefing_state.get('last_desk_1820_date')
is_1820_time = (now_weekday < 5 and 1815 <= now_hm <= 2000)
if is_1820_time or '--force-conditions' in sys.argv:
    if last_desk_1820 != today_str or '--force-conditions' in sys.argv:
        print(f"📋 [THE DESK 18:20] 검증된 조건 해당 종목 발송 시도...")
        try:
            r_1820 = tn.notify_desk_verified_conditions_1820(token, chat_id)
            if r_1820:
                briefing_state['last_desk_1820_date'] = today_str
                _save_state()
                print(f"  💾 18:20 검증조건 브리핑 발송 완료 ({today_str})")
        except Exception as e:
            print(f"  ❌ 18:20 브리핑 오류: {redact_secrets(e)}")

# 3-3. 🌙 [20:30 KST] 미장 개장 전 확인 5가지 (지수/환율/빅테크 프리마켓)
last_desk_2030 = briefing_state.get('last_desk_2030_date')
is_2030_time = (now_weekday < 5 and 2020 <= now_hm <= 2230)
if is_2030_time or '--force-us-premarket' in sys.argv:
    if last_desk_2030 != today_str or '--force-us-premarket' in sys.argv:
        print(f"🌙 [THE DESK 20:30] 미장 개장 전 확인 5가지 발송 시도...")
        try:
            r_2030 = tn.notify_desk_us_premarket_2030(token, chat_id)
            if r_2030:
                briefing_state['last_desk_2030_date'] = today_str
                _save_state()
                print(f"  💾 20:30 미장 개장전 브리핑 발송 완료 ({today_str})")
        except Exception as e:
            print(f"  ❌ 20:30 브리핑 오류: {redact_secrets(e)}")

# 3-4. 📊 [토요일 18:00 KST] THE DESK 주간 결산 5장 카드뉴스 슬라이드 앨범
last_desk_sat = briefing_state.get('last_desk_sat_date')
is_sat_time = (now_weekday == 5 and 1750 <= now_hm <= 2030)
if is_sat_time or '--force-weekly' in sys.argv:
    if last_desk_sat != today_str or '--force-weekly' in sys.argv:
        print(f"📊 [THE DESK 토요일 주간 결산] 5장 카드뉴스 앨범 발송 시도...")
        try:
            r_sat = tn.notify_desk_saturday_weekly_review(token, chat_id)
            if r_sat:
                briefing_state['last_desk_sat_date'] = today_str
                _save_state()
                print(f"  💾 토요일 주간 결산 카드뉴스 발송 완료 ({today_str})")
        except Exception as e:
            print(f"  ❌ 토요일 주간 브리핑 오류: {redact_secrets(e)}")

# ── 브리핑 전용 모드(--briefing-only) 시 조기 종료 ──
if '--briefing-only' in sys.argv:
    print("🏁 [Cloud Runner] --briefing-only 완료: 정기 브리핑 처리 후 즉시 종료합니다.")
    sys.exit(0)

# 4. 장중 포트폴리오 실시간 감시 & 정우영식 점핑 양봉 실시간 스캔 (09:00 ~ 15:30 KST)
if now_weekday < 5 and 900 <= now_hm <= 1530:
    print("📡 장중 실시간 포트폴리오 감시 & 점핑 양봉 돌파 스캔...")
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        port_path = os.path.join(base_dir, 'data', 'my_portfolio.json')
        if os.path.exists(port_path):
            with open(port_path, 'r', encoding='utf-8') as f:
                port = json.load(f)
            
            # quant 데이터 로드
            q_path = os.path.join(base_dir, 'data', 'df_quant_final.csv')
            df_q = pd.read_csv(q_path) if os.path.exists(q_path) else pd.DataFrame()
            
            # 각 보유 종목 점검 (당일 종목당 1회만 발송하여 중복 폭탄 알림 원천 차단)
            if briefing_state.get('sent_stop_loss_date') != today_str:
                briefing_state['sent_stop_loss_date'] = today_str
                briefing_state['sent_stop_loss_codes'] = []

            sent_sl = set(briefing_state.get('sent_stop_loss_codes', []))

            if not df_q.empty and 'Code' in df_q.columns:
                df_q['Code'] = df_q['Code'].astype(str).str.zfill(6)
                for code, item in port.items():
                    c_str = str(code).zfill(6)
                    match = df_q[df_q['Code'] == c_str]
                    if not match.empty:
                        row = match.iloc[0]
                        c_price = float(row.get('Close', 0))
                        live_p = tn.fetch_realtime_current_price(c_str)
                        if live_p > 0:
                            c_price = live_p
                        e_price = float(item.get('entry_price', 0))
                        stop_loss = float(item.get('stop_loss', 0)) if item.get('stop_loss') else e_price * 0.95
                        
                        # 손절선 이탈 감지
                        if c_price > 0 and c_price <= stop_loss and c_str not in sent_sl:
                            sl_sent = tn.notify_daily_sell_signal(
                                ticker=c_str, name=item.get('name', c_str),
                                price=c_price, entry_price=e_price,
                                date=today_str, signal_reason="🛑 손절선 이탈 경고",
                                token=token, chat_id=chat_id
                            )
                            if sl_sent:
                                sent_sl.add(c_str)
                                briefing_state['sent_stop_loss_codes'] = list(sent_sl)
                                _save_state()

        # ── [정우영식 점핑 양봉 돌파 실시간 스캔 (09:30 ~ 15:00)] ──
        if 930 <= now_hm <= 1500 and not df_q.empty and 'Code' in df_q.columns:
            m_path = os.path.join(base_dir, 'data', 'df_full_market.csv')
            df_m_tmp = pd.read_csv(m_path) if os.path.exists(m_path) else pd.DataFrame()
            sent_jumping = briefing_state.get('sent_jumping_codes', [])
            
            if not df_m_tmp.empty and 'Code' in df_m_tmp.columns:
                # 거래대금 상위 종목 중 점핑 양봉 탐색 (ETF/스팩/파생상품 완전 제외)
                if 'Amount' in df_m_tmp.columns:
                    etf_keywords = ['KODEX', 'TIGER', 'ACE', 'KBSTAR', 'SOL', 'ARIRANG', 'HANARO', 'KOSEF', 'PLUS', 'TIMEFOLIO', '스팩', 'ETN', '선물', '인버스', '레버리지', '2X', '3X']
                    is_etf = df_m_tmp['Name'].fillna('').astype(str).str.contains('|'.join(etf_keywords), case=False, regex=True)
                    df_pure = df_m_tmp[~is_etf].copy()
                    df_pure['Code'] = df_pure['Code'].astype(str).str.zfill(6)
                    top_cands = df_pure.sort_values('Amount', ascending=False).head(30)
                    for _, s_row in top_cands.iterrows():
                        c_code = s_row['Code']
                        if c_code in sent_jumping:
                            continue
                        s_close = float(s_row.get('Close', 0))
                        live_p = tn.fetch_realtime_current_price(c_code)
                        if live_p > 0:
                            s_close = live_p
                        s_open = float(s_row.get('Open', s_close)) if 'Open' in s_row else s_close
                        s_low = float(s_row.get('Low', s_open)) if 'Low' in s_row else s_open
                        s_chg = float(s_row.get('ChagesRatio', 0))
                        s_amt = float(s_row.get('Amount', 0)) / 1e8
                        
                        # 4대 점핑 양봉 조건 (시초가 갭 +3~7%, 시초가 방어, 거래대금 100억 이상)
                        gap_est = s_chg - ((s_close - s_open) / s_open * 100) if s_open > 0 else 0
                        if 2.8 <= gap_est <= 7.0 and s_close >= s_open and s_low >= s_open * 0.985 and s_amt >= 100:
                            s_name = str(s_row.get('Name', c_code))
                            body_pct = ((s_close - s_open) / s_open * 100) if s_open > 0 else 0
                            print(f"🔥 점핑 양봉 돌파 포착: {s_name}({c_code})")
                            tn.notify_jumping_candle_breakout(
                                code=c_code, name=s_name,
                                current_price=s_close, open_price=s_open,
                                gap_pct=gap_est, body_pct=body_pct,
                                volume_ratio=250.0, amount_100m=s_amt,
                                resistance_type="20일 수급선 및 전고점",
                                token=token, chat_id=chat_id
                            )
                            sent_jumping.append(c_code)
                            briefing_state['sent_jumping_codes'] = sent_jumping
                            _save_state()
                            break # 한 번에 1개씩 안전 발송
        
        print("  ✅ 장중 포트폴리오 및 점핑 양봉 스캔 완료")
    except Exception as e:
        print(f"  ❌ 장중 포트폴리오 스캔 오류: {redact_secrets(e)}")

# 5. 외부 텔레그램 채널 실시간 속보 & 단타 모니터링 (복수 채널 지원)
# ── 감시 대상 채널 목록 (채널명, 웹 URL, 상태 키) ──
# 5. 외부 텔레그램 채널 실시간 속보 & 단타 모니터링 (11개 채널 통합)
# ── 감시 대상 채널 목록 (채널명, 웹 URL, 상태 키) ──
_EXTERNAL_CHANNELS = [
    ('elite_instructor',    'https://t.me/s/elite_instructor',    'last_elite_post_id'),
    ('trading_spin',        'https://t.me/s/trading_spin',        'last_spin_post_id'),
    ('globaletfi',          'https://t.me/s/globaletfi',          'last_globaletfi_post_id'),
    ('kiwoom_semibat',      'https://t.me/s/kiwoom_semibat',      'last_kiwoom_semibat_post_id'),
    ('gaoshoukorea',        'https://t.me/s/gaoshoukorea',        'last_gaoshoukorea_post_id'),
    ('SAJAnote',            'https://t.me/s/SAJAnote',            'last_sajanote_post_id'),
    ('defence_24',          'https://t.me/s/defence_24',          'last_defence24_post_id'),
    ('hanaglobalbottomup',  'https://t.me/s/hanaglobalbottomup',  'last_hanaglobal_post_id'),
    ('HS_academy',          'https://t.me/s/HS_academy',          'last_hsacademy_post_id'),
    ('kimcharger',          'https://t.me/s/kimcharger',          'last_kimcharger_post_id'),
    ('meritzbae',           'https://t.me/s/meritzbae',           'last_meritzbae_post_id'),
]

try:
    import requests as req
    from bs4 import BeautifulSoup
    from datetime import datetime as _dt_cl, timezone as _tz_cl

    m_path = os.path.join(base_dir, 'data', 'df_full_market.csv')
    df_m_srch = pd.DataFrame()
    if os.path.exists(m_path):
        df_m_srch = pd.read_csv(m_path)

    for ch_name, ch_url, state_key in _EXTERNAL_CHANNELS:
        try:
            r_t = req.get(ch_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=5)
            if r_t.status_code != 200:
                continue

            soup_t = BeautifulSoup(r_t.text, 'html.parser')
            msgs = soup_t.find_all('div', class_='tgme_widget_message')
            if not msgs:
                continue

            saved_p_id = briefing_state.get(state_key, '')

            # 신규 메시지 목록 추출 (저장된 ID 이후의 메시지)
            new_msgs = []
            if not saved_p_id:
                # 최초 실행 시 과거 글 난사 방지: 최신 ID만 저장하고 스킵
                briefing_state[state_key] = msgs[-1].get('data-post', '')
                _save_state()
                continue
            else:
                found_saved = False
                for m in msgs:
                    p_id_cur = m.get('data-post', '')
                    if p_id_cur == saved_p_id:
                        found_saved = True
                        continue
                    if found_saved:
                        new_msgs.append(m)
                # 만약 saved_p_id가 목록에 없으면 최신 글 1개만 검사
                if not found_saved:
                    briefing_state[state_key] = msgs[-1].get('data-post', '')
                    _save_state()
                    continue

            if not new_msgs:
                continue

            for m_item in new_msgs:
                p_id = m_item.get('data-post', '')
                text_el = m_item.find('div', class_='tgme_widget_message_text')
                raw_text = text_el.get_text('\n').strip() if text_el else ''

                if not raw_text or len(raw_text) <= 5:
                    briefing_state[state_key] = p_id
                    _save_state()
                    continue

                # ── [핵심 방어선] 작성 시각 기준 60분 초과 과거 글(Stale Post) 스킵 ──
                _t_el = m_item.find('time')
                time_iso = (_t_el.get('datetime') if _t_el else '') or ''
                is_stale = False
                if time_iso:
                    try:
                        post_dt = _dt_cl.fromisoformat(time_iso.replace('Z', '+00:00'))
                        now_utc = _dt_cl.now(_tz_cl.utc)
                        diff_sec = (now_utc - post_dt).total_seconds()
                        if diff_sec > 3600:  # 60분 초과된 글은 알림 발송 절대 금지
                            is_stale = True
                    except Exception:
                        pass

                if is_stale:
                    briefing_state[state_key] = p_id
                    _save_state()
                    continue

                # 종목명 매칭 탐색 (해시태그 우선 & 독립 단어 매칭만 허용, 부분문자열 오탐 차단)
                matched_dict = None
                if not df_m_srch.empty and 'Name' in df_m_srch.columns:
                    import re
                    hashtags = re.findall(r'#([가-힣a-zA-Z0-9]+)', raw_text)
                    for tag in hashtags:
                        row_tag = df_m_srch[df_m_srch['Name'].astype(str) == tag]
                        if not row_tag.empty:
                            m_row = row_tag.iloc[0]
                            s_cd = str(m_row.get('Code', '')).zfill(6)
                            s_cp = float(m_row.get('Close', 0))
                            s_cr = float(m_row.get('ChagesRatio', 0))
                            matched_dict = {
                                'code': s_cd,
                                'name': tag,
                                'price': s_cp,
                                'change_ratio': s_cr,
                                'quant_score': 85.0,
                                'jumping_status': '실시간 속보 포착',
                                'support_price': s_cp * 0.97
                            }
                            break

                    # 2차 매칭: 본문 텍스트 내 독립 단어 매칭 (3음절 이상 & 일상 단어 철저 배제)
                    if not matched_dict:
                        stopwords = {
                            '오늘', '지금', '시장', '코스피', '코스닥', '지수', '상승', '하락', '기술', '전망',
                            '분석', '대응', '전략', '미국', '한국', '영상', '확인', '진행', '브리핑', '종목',
                            '단타', '마감', '체크', '레이', '선진', '테스', '대상', '모두', '모두들', '플레이',
                            '디스플레이', '헤드라인', '포인트', '이것', '공개', '설명회', '실적', '자료', '이야기',
                            '상황', '기준', '하나', '글로벌', '브레이크', '테스트', '선진국', '가장', '진짜',
                            '사람', '결과', '내용', '생각', '출발', '도착', '하루', '내일', '어제', '이번', '다음'
                        }
                        # 일반 줄글 매칭은 최소 3음절 이상 & 비불용어만 허용 (2글자 일상어 오매칭 원천 차단)
                        df_cand = df_m_srch[~df_m_srch['Name'].isin(stopwords) & (df_m_srch['Name'].astype(str).str.len() >= 3)]
                        for _, m_row in df_cand.iterrows():
                            s_nm = str(m_row.get('Name', ''))
                            # 단어 경계(\b) 또는 앞뒤 공백/문장부호로 둘러싸인 온전한 단어 형태만 매칭
                            pattern = rf'(?:^|[\s\(\)\[\]\,])({re.escape(s_nm)})(?:[\s\(\)\[\]\,\.\!\?]|$)'
                            if re.search(pattern, raw_text):
                                s_cd = str(m_row.get('Code', '')).zfill(6)
                                s_cp = float(m_row.get('Close', 0))
                                s_cr = float(m_row.get('ChagesRatio', 0))
                                matched_dict = {
                                    'code': s_cd,
                                    'name': s_nm,
                                    'price': s_cp,
                                    'change_ratio': s_cr,
                                    'quant_score': 85.0,
                                    'jumping_status': '외부 채널 속보 포착',
                                    'support_price': s_cp * 0.97
                                }
                                break

                # ── [엄격한 즉시 알림 발송 조건] ──
                # 1. 사이드카/서킷브레이커 등 초특급 비상사태
                # 2. 명확한 종목 매칭과 함께 [특징주], 대규모 수주, FDA, 어닝서프라이즈 등 핵심 주가 변동 사건일 때만 즉시 단독 발송
                # (그 외 일반 시황/코멘트는 인텔리전스 풀로만 모으고 낱개 알림은 발송하지 않음)
                _fw_el = m_item.find(class_='tgme_widget_message_forwarded_from_name')
                post_meta = {
                    'channel': p_id.split('/')[0],
                    'post_id': p_id.split('/')[-1],
                    'time_iso': time_iso,
                    'forwarded_from': _fw_el.get_text(strip=True) if _fw_el else '',
                    'urls': [a.get('href') for a in (text_el.find_all('a') if text_el else [])
                             if (a.get('href') or '').startswith('http')],
                }

                CRISIS_KEYWORDS = ['서킷브레이커', '사이드카', '거래정지', '변동성완화장치', '비상계엄', '디폴트']
                SURGE_KEYWORDS = ['[특징주]', '특징주', '공급계약', '대규모 수주', 'FDA 승인', '어닝 서프라이즈', '상한가']

                is_crisis = any(k in raw_text for k in CRISIS_KEYWORDS)
                is_stock_surge = (matched_dict is not None) and any(k in raw_text for k in SURGE_KEYWORDS)

                if (is_crisis or is_stock_surge) and len(raw_text) >= 30:
                    tn.notify_external_channel_alert(
                        channel_name=ch_name,
                        raw_message=raw_text,
                        matched_stock=matched_dict,
                        token=token,
                        chat_id=chat_id,
                        post_meta=post_meta
                    )
                    import time
                    time.sleep(0.5)

                briefing_state[state_key] = p_id
                _save_state()

        except Exception as ch_e:
            print(f"  ⚠️ {ch_name} 모니터링 개별 오류: {redact_secrets(ch_e)}")
            continue

except Exception as e:
    print(f"  ❌ 외부 채널 모니터링 전체 오류: {redact_secrets(e)}")

# ── 6. 텔레그램 대기 중인 사용자 원터치 버튼 & 대화형 명령어 즉시 응답 ──
try:
    if token and chat_id:
        import requests as req
        upd_url = f"https://api.telegram.org/bot{token}/getUpdates?timeout=2"
        upd_res = req.get(upd_url, timeout=5)
        if upd_res.status_code == 200:
            upd_json = upd_res.json()
            if upd_json.get('ok') and upd_json.get('result'):
                last_upd_id = 0
                for item in upd_json['result']:
                    u_id = item.get('update_id', 0)
                    last_upd_id = max(last_upd_id, u_id)
                    u_msg = item.get('message', {})
                    u_sender = str(u_msg.get('chat', {}).get('id', ''))
                    u_text = u_msg.get('text', '')
                    
                    if u_text and u_sender:
                        # 보안: 등록된 대표 채팅 ID만 명령 허용
                        if str(u_sender) != str(chat_id).strip():
                            print(f"🚫 [Cloud Runner] 미등록 사용자({u_sender}) 명령 차단")
                            continue
                        print(f"💬 [Cloud Runner] 텔레그램 사용자 버튼/명령어 감지: '{u_text}' from {u_sender}")
                        
                        def _cloud_context_fn(q_type, **kw):
                            if q_type == 'quant_top':
                                q_file = os.path.join(base_dir, 'data', 'df_quant_final.csv')
                                if os.path.exists(q_file):
                                    df_q_sub = pd.read_csv(q_file)
                                    if not df_q_sub.empty and 'Total_Score' in df_q_sub.columns:
                                        # ETF 제외
                                        kw_filter = ['KODEX', 'TIGER', 'ACE', 'KBSTAR', 'SOL', '스팩', '선물', '인버스', '레버리지']
                                        pat = '|'.join(kw_filter)
                                        df_q_sub = df_q_sub[~df_q_sub['Name'].astype(str).str.contains(pat, case=False, regex=True)]
                                        top3 = df_q_sub.sort_values(['Total_Score', 'Amount'], ascending=[False, False]).head(3)
                                        res_list = []
                                        for _, r in top3.iterrows():
                                            res_list.append({
                                                'code': str(r.get('Code', '')).zfill(6),
                                                'name': str(r.get('Name', '')),
                                                'score': float(r.get('Total_Score', 0)),
                                                'price': float(r.get('Close', 0)),
                                                'chg': float(r.get('ChagesRatio', 0))
                                            })
                                        return res_list
                                return []
                            elif q_type == 'portfolio':
                                p_file = os.path.join(base_dir, 'data', 'my_portfolio.json')
                                m_file = os.path.join(base_dir, 'data', 'df_full_market.csv')
                                if os.path.exists(p_file):
                                    with open(p_file, 'r', encoding='utf-8') as pf:
                                        p_data = json.load(pf)
                                    df_m_map = pd.read_csv(m_file) if os.path.exists(m_file) else pd.DataFrame()
                                    t_ent, t_ev = 0.0, 0.0
                                    p_items = []
                                    for c_k, v_info in p_data.items():
                                        ep = float(v_info.get('entry_price', 0))
                                        qty = float(v_info.get('qty', 0))
                                        cur_p = ep
                                        if not df_m_map.empty and 'Code' in df_m_map.columns:
                                            m_row = df_m_map[df_m_map['Code'].astype(str).str.zfill(6) == str(c_k).zfill(6)]
                                            if not m_row.empty:
                                                cur_p = float(m_row.iloc[0]['Close'])
                                        pnl_p = ((cur_p - ep) / ep * 100) if ep > 0 else 0
                                        t_ent += ep * qty
                                        t_ev += cur_p * qty
                                        p_items.append({'name': v_info.get('name', c_k), 'cur_price': cur_p, 'pnl_pct': pnl_p})
                                    t_pnl = t_ev - t_ent
                                    t_pct = (t_pnl / t_ent * 100) if t_ent > 0 else 0
                                    return {'items': p_items, 'tot_eval': t_ev, 'tot_pnl': t_pnl, 'tot_pct': t_pct}
                                return {'items': [], 'tot_eval': 0, 'tot_pnl': 0, 'tot_pct': 0}
                            elif q_type == 'market':
                                ks_val = 0.0
                                try:
                                    r_ks = req.get('https://api.stock.naver.com/index/KOSPI/basic', headers={'User-Agent': 'Mozilla/5.0'}, timeout=3)
                                    if r_ks.status_code == 200:
                                        ks_val = float(str(r_ks.json().get('closePrice', '0')).replace(',', ''))
                                except Exception:
                                    pass
                                return {'kospi_close': ks_val, 'kospi_chg': 0.0, 'b_ma5': 15.0, 'b_status': '정상', 'stock_ratio': 70, 'cash_ratio': 30}
                            elif q_type == 'stock_chart':
                                target_c = kw.get('code', '')
                                from chart_image_generator import fetch_stock_chart_df
                                return fetch_stock_chart_df(target_c)
                            return {}

                        tn.process_incoming_command(
                            token=token,
                            chat_id=u_sender,
                            cmd_text=u_text,
                            context_fn=_cloud_context_fn
                        )
                        print(f"  ✅ 텔레그램 버튼/명령어 '{u_text}' 응답 발송 완료")
                
                # 처리된 메시지 오프셋 갱신 (중복 처리 방지)
                if last_upd_id > 0:
                    req.get(f"https://api.telegram.org/bot{token}/getUpdates?offset={last_upd_id + 1}&timeout=1", timeout=3)

except Exception as cmd_err:
    print(f"DEBUG: Cloud Runner 텔레그램 명령어 처리 오류: {redact_secrets(cmd_err)}")

print("🏁 [Cloud Runner] 완료")
