# -*- coding: utf-8 -*-
"""
send_closing_briefing.py
-------------------------
평일 정규장 마감 직후 매일 15:40(KST) 정각에
1. 오늘 시장 3대 수급 동향 및 코스피/코스닥 결산
2. 외국인 선물 및 장 후반 수급 기류 분석
3. 자금 쏠림 주도 섹터
4. 대표님 계좌 포트폴리오 결산
5. 내일 시초가 시나리오별 실전 가이드 및 보유 종목별 핀포인트 액션
6. 퀀트 TOP 유망주
를 초고속 집계하여 텔레그램으로 발송하는 전용 스크립트입니다.
로컬 PC 실행 여부와 무관하게 GitHub Actions 클라우드에서 100% 독립 실행됩니다.
"""

import os
import sys
import json
import pandas as pd
from datetime import datetime, timezone, timedelta

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# 1. 한국 표준시(KST) 강제 고정
KST = timezone(timedelta(hours=9))
now_kst = datetime.now(KST)
now_hm = now_kst.hour * 100 + now_kst.minute
now_weekday = now_kst.weekday()
today_str = now_kst.strftime('%Y%m%d')

print(f"🌙 [Closing Briefing Sender] 기동: {now_kst.strftime('%Y-%m-%d %H:%M:%S')} KST (weekday={now_weekday}, hm={now_hm})")

# 주말(토, 일)이면 스킵
if now_weekday >= 5:
    print("  ⏭️ 주말이므로 장마감 브리핑을 건너뜁니다.")
    sys.exit(0)

base_dir = os.path.dirname(os.path.abspath(__file__))

# 2. 텔레그램 토큰 로드 (Secrets -> secrets.toml -> Fallback)
token = os.environ.get("TELEGRAM_BOT_TOKEN")
chat_id = os.environ.get("TELEGRAM_CHAT_ID")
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

# 3. 중복 발송 방지 상태 확인
state_file = os.path.join(base_dir, 'data', 'last_briefing_state.json')
os.makedirs(os.path.dirname(state_file), exist_ok=True)
briefing_state = {}
if os.path.exists(state_file):
    try:
        with open(state_file, 'r', encoding='utf-8') as f:
            briefing_state = json.load(f)
    except Exception:
        briefing_state = {}

last_closing = briefing_state.get('last_closing_date')
force_flag = os.environ.get("FORCE_SEND", "0") == "1"

if not force_flag and last_closing == today_str:
    print(f"  ⏭️ 오늘({today_str}) 이미 장마감 브리핑이 발송 완료되었습니다. 스킵합니다.")
    sys.exit(0)

print(f"🚀 장마감 브리핑 데이터 집계 및 생성 중 ({today_str})...")

# 4. 포트폴리오 및 시세 로드
port_path = os.path.join(base_dir, 'data', 'my_portfolio.json')
m_path = os.path.join(base_dir, 'data', 'df_full_market.csv')
tot_eval = 0.0
tot_entry = 0.0
port_count = 0
port_data = {}
df_m_tmp = pd.DataFrame()

if os.path.exists(port_path):
    try:
        with open(port_path, 'r', encoding='utf-8') as f:
            port_data = json.load(f)
        port_count = len(port_data)
        if os.path.exists(m_path):
            df_m_tmp = pd.read_csv(m_path)
        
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
    except Exception as e:
        print(f"DEBUG: 포트폴리오 집계 오류: {e}")

tot_pnl = tot_eval - tot_entry
tot_pct = ((tot_eval - tot_entry) / tot_entry * 100) if tot_entry > 0 else 0.0

# 5. 시장 수급 및 선물/환율 동향
sum_path = os.path.join(base_dir, 'data', 'df_market_summary.csv')
in_path = os.path.join(base_dir, 'data', 'df_supply_intraday.csv')
mkt_lines = []
fx_val = None

if os.path.exists(sum_path):
    try:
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
    except Exception as e:
        print(f"DEBUG: 시장 요약 집계 오류: {e}")

if fx_val:
    mkt_lines.append(f"└ <b>원/달러</b>: {fx_val}")
mkt_text = "\n".join(mkt_lines) if mkt_lines else "코스피/코스닥 정규장 마감 완료"

# 6. 장 후반 외인 수급 가속도 & 선물 기류
late_diff = 0
late_trend_str = "장 후반 외인 수급 데이터 없음"
fut_impact_str = "내일 08:45 선물 개장 직후 베이시스(선물-현물 스프레드) 방향만 확인"

if os.path.exists(in_path):
    try:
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
    except Exception as e:
        print(f"DEBUG: 일중 수급 분석 오류: {e}")

fut_text = (
    f"├ <b>장 후반(14:00~15:30) 수급 기류</b>: {late_trend_str}\n"
    f"└ 💡 <b>선물/수급 핵심 시사점</b>: {fut_impact_str}"
)

# 7. 주도 섹터 (퀀트풀 실측 강도 + 수급 집중 주도주)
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

# 8. 내일 시초가 대응 (확률·갭폭 단정 없이 수급 기준만 제시)
if late_diff < -500:
    open_forecast = "🔻 <b>[내일 시초가]</b>: <b>장 후반 외인 매도 우위</b> → 갭하락 시 투매 동참 금지"
    open_guide = "   ⏱️ <b>09:00~09:20 [패닉 투매 금지]</b>: 시초가 15분 관망, 전일 저점 지지 + 09:20 이후 외인 선물 순매수 전환 확인 시 대응"
elif late_diff > 500:
    open_forecast = "🔺 <b>[내일 시초가]</b>: <b>장 후반 외인 매수 우위</b> → 갭상승 시 추격 금지"
    open_guide = "   ⏱️ <b>09:00~09:15 [추격매수 금지]</b>: 갭상승 후 차익 매물 윗꼬리 주의, 보유 수익주 분할 익절"
else:
    open_forecast = "⚖️ <b>[내일 시초가]</b>: <b>장 후반 외인 수급 중립</b> → 방향 확인 전 진입 자제"
    open_guide = "   ⏱️ <b>09:00~09:15 [방향성 확인]</b>: 08:45 코스피200 선물 베이시스 방향 확인 후 주도주만 압축 공략"

# 8-1. 보유 종목 액션 (08:00·15:40 공통 비중×손실 우선순위)
port_action_text = ""
if port_data and not df_m_tmp.empty:
    try:
        port_action_text = tn.build_dynamic_portfolio_morning_guide(port_data, df_m_tmp, include_header=False)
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

# 9. 텔레그램 발송
print("📤 [Telegram] 장마감 결산 브리핑 발송 시도...")
r1 = tn.notify_closing_briefing(
    token=token, chat_id=chat_id,
    total_eval=tot_eval, total_pnl=tot_pnl, total_pct=tot_pct,
    port_count=port_count,
    market_summary_text=mkt_text,
    foreign_futures_text=fut_text,
    leading_sectors_text=sec_text,
    tomorrow_strategy_text=strat_text
)

# 10. 퀀트 TOP 1 추천
r2 = False
q_path = os.path.join(base_dir, 'data', 'df_quant_final.csv')
if os.path.exists(q_path):
    try:
        df_q_pick = pd.read_csv(q_path)
        if not df_q_pick.empty:
            top1 = df_q_pick.iloc[0]
            t_code = str(int(top1.get('Code', 0)) if pd.notna(top1.get('Code')) else '').zfill(6)
            # 신규 상장주 제외 체크
            is_new = False
            try:
                import FinanceDataReader as _fdr
                _dh = _fdr.DataReader(t_code)
                if len(_dh) < 60:
                    is_new = True
            except Exception:
                pass
            
            if not is_new:
                r2 = tn.notify_quant_top_pick(
                    token=token, chat_id=chat_id,
                    ticker=t_code,
                    name=str(top1.get('Name', '')),
                    score=float(top1.get('Total_Score_Adj', top1.get('Total_Score', 0))),
                    price=float(top1.get('Close', 0)),
                    chg_rate=float(top1.get('ChagesRatio', 0)),
                    force_send=True
                )
    except Exception as _qe:
        print(f"DEBUG: 퀀트 추천 발송 에러: {_qe}")

print(f"✅ 장마감 브리핑 전송 완료 (r1={r1}, r2={r2})")

if r1 or r2:
    briefing_state['last_closing_date'] = today_str
    try:
        with open(state_file, 'w', encoding='utf-8') as f:
            json.dump(briefing_state, f, ensure_ascii=False, indent=2)
        print(f"💾 마감 브리핑 성공 상태 저장 완료 ({today_str})")
    except Exception as se:
        print(f"DEBUG: 상태 파일 저장 실패: {se}")
