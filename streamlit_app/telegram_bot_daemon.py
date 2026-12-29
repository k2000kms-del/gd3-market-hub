# -*- coding: utf-8 -*-
"""
telegram_bot_daemon.py
----------------------
GD 3.0 Market Hub - 텔레그램 양방향 스마트 비서 상시 구동 데몬.
Streamlit 실행 여부와 무관하게 24시간 백그라운드에서
대표님의 버튼 클릭 및 명령어를 0.5초 내로 즉시 응답합니다.
"""

import os

try:
    from notifier_fixes import redact_secrets
except Exception:
    def redact_secrets(text) -> str:
        import re as _re
        return _re.sub(r"bot\d{5,}:[A-Za-z0-9_-]{20,}", "bot***", str(text))
import sys
import time
import json
import threading
import urllib.request
import urllib.parse
import pandas as pd

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from telegram_notifier import process_incoming_command, notify_external_channel_alert, send_aggregated_channel_briefing
from chart_image_generator import fetch_stock_chart_df, generate_stock_chart_image
from notifier_fixes import (
    is_crypto_junk, is_duplicate_ko, stock_mentioned, lag_info,
    heartbeat_start, heartbeat_tick,
)

def _load_secrets():
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID', '')
    for s_path in [
        os.path.join(CURRENT_DIR, '.streamlit', 'secrets.toml'),
        os.path.join(CURRENT_DIR, 'streamlit_app', '.streamlit', 'secrets.toml'),
        os.path.join(os.path.dirname(CURRENT_DIR), '.streamlit', 'secrets.toml')
    ]:
        if os.path.exists(s_path):
            try:
                import toml
                s = toml.load(s_path)
                token = token or s.get('TELEGRAM_BOT_TOKEN', '')
                chat_id = chat_id or s.get('TELEGRAM_CHAT_ID', '')
            except Exception:
                pass
    return (token or "").strip(), str(chat_id or "").strip()

def _load_csv_safely(fname: str) -> pd.DataFrame:
    p = os.path.join(CURRENT_DIR, 'data', fname)
    if os.path.exists(p):
        try:
            return pd.read_csv(p)
        except Exception:
            pass
    return pd.DataFrame()

def _clean_channel_text(text: str) -> str:
    """채널 원문에서 링크, 불필요한 공백, 줄바꿈, 광고성 문구, 코인/가상자산을 제거하여 순수 주식 핵심 내용만 정제."""
    if not text:
        return ""
    import re
    # 1. URL 제거
    t = re.sub(r'https?://\S+', '', text)
    # 2. 해시태그 기호만 제거
    t = re.sub(r'#([가-힣a-zA-Z0-9]+)', r'\1', t)
    # 3. 3줄 이상의 과도한 연속 줄바꿈 및 공백 압축
    t = re.sub(r'\n{3,}', '\n\n', t)
    t = re.sub(r'[ \t]+', ' ', t)

    # 4. 채널 홍보/인사말/동영상 유도 문구 필터링
    junk_patterns = [
        r'채널에 들어오셨습니다.*', r'무료 입장.*', r'구독과 좋아요.*',
        r'오늘의 영상이 지금 막 공개되었습니다.*', r'유튜브에서 확인.*',
        r'좋은 아침입니다.*', r'굿나잇.*', r'퇴근하겠습니다.*'
    ]
    for jp in junk_patterns:
        t = re.sub(jp, '', t, flags=re.IGNORECASE)

    # 5. 코인/가상자산/크립토/단순 선물 메모 100% 원천 차단 (국내/해외 주식 전용)
    #    [수정] 부분문자열 오탐(Ethernet, Solar 등) 방지 → notifier_fixes.is_crypto_junk 사용
    if is_crypto_junk(t):
        return ""

    t = t.strip()
    # 6. 정제 후 유효 글자 수가 35자 미만이면 영양가 없는 단순 1줄 메모/껍데기로 간주하여 영구 탈락
    hangul_or_eng = len(re.findall(r'[가-힣a-zA-Z0-9]', t))
    if hangul_or_eng < 35:
        return ""
    return t

def _normalize_text_for_dedup(text: str) -> str:
    """채널 접두어, 대괄호 태그, URL, 특수문자, 불필요한 공백을 제거하여 핵심 단어 위주로 정규화."""
    import re
    t = re.sub(r'https?://\S+', '', text)
    t = re.sub(r'\[[^\]]*\]', '', t)
    t = t.replace('#', '')
    t = re.sub(r'[^\w\s가-힣a-zA-Z0-9]', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()

def _is_duplicate_content(new_text: str, existing_texts: list, threshold: float = 0.55) -> bool:
    """새로운 텍스트가 기존 텍스트 목록과 핵심 내용이 중복(유사도 threshold 이상)되는지 정밀 판별."""
    if is_duplicate_ko(new_text, existing_texts):   # [추가] 한글 재작성 기사 중복 판정
        return True
    norm_new = _normalize_text_for_dedup(new_text)
    if len(norm_new) < 8:
        return False
    
    words_new = set(w for w in norm_new.split() if len(w) >= 2)
    if not words_new:
        return False

    prefix_new = norm_new[:30]

    for ex in existing_texts:
        if not ex:
            continue
        norm_ex = _normalize_text_for_dedup(ex)
        if not norm_ex:
            continue
        
        # 1) 앞부분 30자 일치 여부 (핵심 도입부 동일)
        if len(norm_new) >= 20 and len(norm_ex) >= 20:
            if prefix_new in norm_ex or norm_ex[:30] in norm_new:
                return True

        # 2) 단어 기반 자카드 유사도 (Jaccard similarity)
        words_ex = set(w for w in norm_ex.split() if len(w) >= 2)
        if not words_ex:
            continue
        
        intersection = len(words_new & words_ex)
        union = len(words_new | words_ex)
        if union > 0 and (intersection / union) >= threshold:
            return True
                
        # 3) 포함 관계 (신규 단어의 70% 이상이 기존 텍스트에 포함된 경우)
        if len(words_new) >= 4 and (intersection / len(words_new)) >= 0.70:
            return True

    return False

def _save_to_intelligence_pool(ch_name: str, raw_text: str, matched_dict: dict = None):
    """외부 채널의 유익한 분석글/시황 정보를 모아 아침 및 마감 브리핑의 1급 자료로 활용할 수 있도록 적재 (중복 완벽 배제)."""
    clean_text = _clean_channel_text(raw_text)
    if len(clean_text) < 25:
        # 빈 껍데기, 링크만 있는 글, 단순 인사말 등은 저장하지 않음
        return

    pool_file = os.path.join(CURRENT_DIR, 'data', 'channel_intelligence_pool.json')
    try:
        items = []
        if os.path.exists(pool_file):
            try:
                with open(pool_file, 'r', encoding='utf-8') as pf:
                    items = json.load(pf)
            except Exception:
                items = []
        if not isinstance(items, list):
            items = []

        # ── [중복 방지 (고도화: 접두어 정규화 및 단어 유사도 기반 100% 중복 차단)] ──
        existing_texts = [it.get('text', '') for it in items if isinstance(it, dict)]
        if _is_duplicate_content(clean_text, existing_texts, threshold=0.50):
            return

        now_ts = time.time()
        # ── [24시간 지난 오래된 시황 자동 정리 (신선도 유지)] ──
        items = [
            it for it in items 
            if isinstance(it, dict) and (now_ts - it.get('created_ts', now_ts)) < 86400
        ]

        new_entry = {
            "channel": ch_name,
            "timestamp": time.strftime('%Y-%m-%d %H:%M:%S'),
            "created_ts": now_ts,
            "text": clean_text[:600],
            "snippet": clean_text[:50],
            "stock": matched_dict.get('name') if matched_dict else None
        }
        items.append(new_entry)
        # 최신 40개 유지
        if len(items) > 40:
            items = items[-40:]

        os.makedirs(os.path.dirname(pool_file), exist_ok=True)
        with open(pool_file, 'w', encoding='utf-8') as pf:
            json.dump(items, pf, ensure_ascii=False, indent=2)
    except Exception as ex:
        pass

def _run_external_channels_scanner(token: str, chat_id: str):
    """외부 텔레그램 채널(11개)을 60초마다 실시간 감시하여 단타 브리핑 즉시 포착."""
    state_file = os.path.join(CURRENT_DIR, 'data', 'last_briefing_state.json')
    _EXTERNAL_CHANNELS = [
        # ── 기존 채널 ──────────────────────────────────────────
        ('elite_instructor',    'https://t.me/s/elite_instructor',    'last_elite_post_id'),
        ('trading_spin',        'https://t.me/s/trading_spin',        'last_spin_post_id'),
        # ── 신규 추가 채널 (2026-09-16) ─────────────────────────
        ('globaletfi',          'https://t.me/s/globaletfi',          'last_globaletfi_post_id'),       # 하나 Global ETF 박승진
        ('kiwoom_semibat',      'https://t.me/s/kiwoom_semibat',      'last_kiwoom_semibat_post_id'),   # 키움 반도체/이차전지 PRIME
        ('gaoshoukorea',        'https://t.me/s/gaoshoukorea',        'last_gaoshoukorea_post_id'),     # 재야의 고수들
        ('SAJAnote',            'https://t.me/s/SAJAnote',            'last_sajanote_post_id'),         # Sajah의 투자 노트
        ('defence_24',          'https://t.me/s/defence_24',          'last_defence24_post_id'),        # 우주방산AI로봇 아카이브
        ('hanaglobalbottomup',  'https://t.me/s/hanaglobalbottomup',  'last_hanaglobal_post_id'),       # 하나증권 해외주식분석
        ('HS_academy',          'https://t.me/s/HS_academy',          'last_hsacademy_post_id'),        # HS아카데미 이효석
        ('kimcharger',          'https://t.me/s/kimcharger',          'last_kimcharger_post_id'),       # 김찰저의 관심과 생각
        ('meritzbae',           'https://t.me/s/meritzbae',           'last_meritzbae_post_id'),        # 메리츠 조선/방산 베기연
    ]

    time.sleep(3) # 메인 봇 초기화 대기
    print("📡 [실시간 데몬] 외부 채널 11개 60초 감시 스레드 가동")

    briefing_buffer = []
    buffer_first_added_ts = None

    _hb_path = os.path.join(CURRENT_DIR, 'data', 'scanner_heartbeat.txt')   # [추가] 스캐너 생존 진단
    heartbeat_start(_hb_path)

    while True:
        heartbeat_tick(_hb_path)                                              # [추가]
        try:
            # 주말 및 KRX 법정 공휴일/휴장일에는 외부 채널 감시 및 알림 발송 전면 중단
            from telegram_notifier import is_krx_market_open_day
            if not is_krx_market_open_day():
                time.sleep(60)
                continue

            briefing_state = {}
            if os.path.exists(state_file):
                try:
                    with open(state_file, 'r', encoding='utf-8') as f:
                        briefing_state = json.load(f)
                except Exception:
                    briefing_state = {}

            df_m_srch = _load_csv_safely('df_full_market.csv')

            for ch_name, ch_url, state_key in _EXTERNAL_CHANNELS:
                try:
                    time.sleep(1.0) # 텔레그램 서버 Rate Limit(429) 방지를 위한 젠틀 딜레이
                    import requests as req
                    from bs4 import BeautifulSoup
                    r_t = req.get(ch_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=5)
                    if r_t.status_code != 200:
                        continue

                    soup_t = BeautifulSoup(r_t.text, 'html.parser')
                    msgs = soup_t.find_all('div', class_='tgme_widget_message')
                    if not msgs:
                        continue

                    saved_p_id = briefing_state.get(state_key, '')
                    new_msgs = []
                    if not saved_p_id:
                        # ── [최초 감시 등록 시] 과거 글 알림 발송 절대 금지 ──
                        # 현재 시점 최신 글의 ID만 기록하고 바로 다음 채널로 이동
                        briefing_state[state_key] = msgs[-1].get('data-post', '')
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
                        if not found_saved:
                            # 저장된 ID를 못 찾은 경우(너무 많은 글이 지난 경우)에도 과거 글 난사를 방지하기 위해 최신 ID만 갱신
                            briefing_state[state_key] = msgs[-1].get('data-post', '')
                            continue

                    if not new_msgs:
                        continue

                    # ── [이번 채널 루프에서 단 1건만 발송 허용 (배치 묶음 스팸 발송 차단)] ──
                    channel_alert_sent = False

                    for m_item in new_msgs:
                        p_id = m_item.get('data-post', '')
                        text_el = m_item.find('div', class_='tgme_widget_message_text')
                        raw_text = text_el.get_text('\n').strip() if text_el else ''

                        # [추가] 원문 메타(원문 시각·전달 출처·링크)와 지연(stale) 판정
                        _t_el = m_item.find('time')
                        _fw_el = m_item.find(class_='tgme_widget_message_forwarded_from_name')
                        post_meta = {
                            'channel': p_id.split('/')[0],
                            'post_id': p_id.split('/')[-1],
                            'time_iso': (_t_el.get('datetime') if _t_el else '') or '',
                            'forwarded_from': _fw_el.get_text(strip=True) if _fw_el else '',
                            'urls': [a.get('href') for a in (text_el.find_all('a') if text_el else [])
                                     if (a.get('href') or '').startswith('http')],
                        }
                        _, _lag_min = lag_info(post_meta['time_iso'])
                        is_stale = (_lag_min is not None and _lag_min > 90)   # 90분 넘은 글은 '속보' 대신 취합 버퍼로

                        # 1. 텍스트 정제 (링크, 공백, 줄바꿈, 인사말 제거)
                        clean_text = _clean_channel_text(raw_text)

                        # 2. 해시태그(#종목명) 및 정밀 종목 매칭
                        matched_dict = None
                        if not df_m_srch.empty and 'Name' in df_m_srch.columns:
                            import re
                            hashtags = re.findall(r'#([가-힣a-zA-Z0-9]+)', raw_text)
                            body_wo_tags = re.sub(r'#\S+', '', raw_text)   # [추가] 태그를 뺀 본문
                            for tag in hashtags:
                                if not stock_mentioned(body_wo_tags, tag):  # [추가] 태그만 달린 종목은 제외
                                    continue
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
                                        'jumping_status': '외부 채널 핵심 종목 포착 🟢'
                                        # [삭제] 'quant_score': 85.0 (고정값), 'support_price': s_cp * 0.97 (계산식 아님)
                                    }
                                    break

                        # ── [엄격한 실시간 즉시 알림 트리거] ──
                        # A) 국내/글로벌 시장 긴급 조치 및 초특급 매크로 위기 (즉시 단독 긴급 알림!)
                        MACRO_CRISIS_KEYWORDS = [
                            '서킷브레이커', '사이드카', '매수 사이드카', '매도 사이드카', '매수사이드카', '매도사이드카',
                            'circuit breaker', 'sidecar', '거래정지', '변동성완화장치', '동적VI', '정적VI',
                            '비상계엄', '계엄령', '전면전', '공습경보', '디폴트', '뱅크런'
                        ]
                        # B) 국내 상장 종목의 주가를 즉각 튀게 만드는 핵심 호재/악재 공시
                        STOCK_SURGE_KEYWORDS = [
                            '[특징주]', '특징주', '공급계약', '대규모 수주', '수주공시', 
                            'FDA 승인', '임상 성공', '상한가', '공개매수', '경영권 분쟁', 
                            '무상증자', '기술수출', '라이선스 아웃', '어닝 서프라이즈',
                            '횡령', '배임', '감사의견'
                        ]
                        EXCLUDE_KEYWORDS = [
                            '교통사고', '음주운전', '마약', '열애', '이혼', '청문회', 
                            '특검', '국회의원', '여당', '야당', '날씨', '단독포토', '포토', 
                            '연예', '아이돌', '케이팝', '학폭', '사망사고', '이벤트', '구독'
                        ]

                        is_macro_crisis = any(k in clean_text for k in MACRO_CRISIS_KEYWORDS)
                        is_stock_event  = (matched_dict is not None) and any(k in clean_text for k in STOCK_SURGE_KEYWORDS)
                        has_exclude_kw  = any(k in clean_text for k in EXCLUDE_KEYWORDS)

                        # ★ 핵심 원칙:
                        # 1. 국내 증시 비상사태이거나, 명확한 국내 종목 호재/악재가 특정될 때만 알림!
                        # 2. 해외 시장 통계, 옵션 만기일 분석, 개인 시황 코멘트 등은 100% 알림 미발송 (풀로만 저장)
                        is_urgent = (
                            (is_macro_crisis or is_stock_event)
                            and not has_exclude_kw
                            and len(clean_text) >= 40
                            and not channel_alert_sent  # 이번 배치에서 아직 발송 안 한 경우만
                            and not is_stale            # [추가] 90분 넘은 글은 속보 대신 취합 버퍼로
                        )

                        if is_urgent:
                            now_ts = time.time()
                            recent_urgent = briefing_state.get('recent_urgent_alerts', [])
                            recent_urgent = [a for a in recent_urgent if isinstance(a, dict) and (now_ts - a.get('time', 0)) < 1800]

                            # ── [방어 1: 전체 채널 통합 전역 쿨다운 (최소 5분 동안 연속 알림 금지)] ──
                            last_global_alert_ts = max([a.get('time', 0) for a in recent_urgent], default=0)
                            if (now_ts - last_global_alert_ts) < 300:
                                print(f"[{time.strftime('%H:%M:%S')}] ⏸️ [전역 쿨다운 5분] 연속 알림 방지 — 브리핑 풀로 안전 저장: {clean_text[:30]}...")
                                _save_to_intelligence_pool(ch_name, clean_text, matched_dict)
                                briefing_state[state_key] = p_id
                                continue

                            # ── [방어 2: 동일 채널 쿨다운 (최소 15분 이내 재발송 차단)] ──
                            same_ch_recent = [a for a in recent_urgent if a.get('channel') == ch_name and (now_ts - a.get('time', 0)) < 900]
                            if same_ch_recent:
                                print(f"[{time.strftime('%H:%M:%S')}] ⏸️ [{ch_name}] 동일 채널 15분 쿨다운 적용 — 브리핑 풀 저장")
                                _save_to_intelligence_pool(ch_name, clean_text, matched_dict)
                                briefing_state[state_key] = p_id
                                continue

                            # ── [방어 3: 동일 종목 30분 중복 차단] ──
                            if matched_dict:
                                same_stock_recent = [a for a in recent_urgent if a.get('stock') == matched_dict.get('name') and (now_ts - a.get('time', 0)) < 1800]
                                if same_stock_recent:
                                    print(f"[{time.strftime('%H:%M:%S')}] ⏭️ [{matched_dict.get('name')}] 동일 종목 30분 내 중복 — 스킵")
                                    _save_to_intelligence_pool(ch_name, clean_text, matched_dict)
                                    briefing_state[state_key] = p_id
                                    continue

                            # ── [방어 4: 내용 유사도 중복 차단] ──
                            existing_urgent_texts = [a.get('text', '') for a in recent_urgent]
                            if _is_duplicate_content(clean_text, existing_urgent_texts, threshold=0.45):
                                print(f"[{time.strftime('%H:%M:%S')}] ⏭️ [중복 방지] {ch_name} 유사 속보 이미 발송됨 (스킵): {clean_text[:40]}...")
                                _save_to_intelligence_pool(ch_name, clean_text, matched_dict)
                            else:
                                notify_external_channel_alert(
                                    channel_name=ch_name,
                                    raw_message=clean_text,
                                    matched_stock=matched_dict,
                                    token=token,
                                    chat_id=chat_id,
                                    post_meta=post_meta
                                )
                                s_desc = matched_dict['name'] if matched_dict else '국내증시비상'
                                print(f"[{time.strftime('%H:%M:%S')}] 🚨 {ch_name} 엄선 속보 발송 완료: [{p_id}] ({s_desc})")
                                channel_alert_sent = True  # 이번 배치에서 발송 완료 마킹

                                recent_urgent.append({
                                    'time': now_ts,
                                    'text': clean_text[:300],
                                    'channel': ch_name,
                                    'stock': matched_dict.get('name') if matched_dict else None
                                })
                                briefing_state['recent_urgent_alerts'] = recent_urgent[-20:]
                                time.sleep(0.5)
                        else:
                            # ── [스마트 취합 브리핑 버퍼 및 인텔리전스 풀 적재] ──
                            # 낱개로 쪼개서 쏘지 않고, 모아서 Gemini가 '단 하나의 스마트 브리핑'으로 요약 발송하도록 적재!
                            _save_to_intelligence_pool(ch_name, clean_text, matched_dict)
                            if len(clean_text) >= 25 and not has_exclude_kw:
                                briefing_buffer.append({
                                    'channel': ch_name,
                                    'text': clean_text,
                                    'stock': matched_dict.get('name') if matched_dict else None
                                })
                                if buffer_first_added_ts is None:
                                    buffer_first_added_ts = time.time()

                        briefing_state[state_key] = p_id

                    with open(state_file, 'w', encoding='utf-8') as f:
                        json.dump(briefing_state, f, ensure_ascii=False, indent=2)

                except Exception as ch_err:
                    print(f"[scanner] {ch_name} 처리 오류: {ch_err!r}")   # [수정] 예외 삼킴 제거

            # ── [전 채널 통합 3분 수집 윈도우: 3분 동안 모인 모든 채널 글 취합 요약 발송] ──
            now_agg = time.time()
            if briefing_buffer and buffer_first_added_ts:
                collection_duration = now_agg - buffer_first_added_ts
                # 서로 다른 채널 글이 2개 이상 모였거나, 첫 글 등록 후 3분(180초) 경과 시 즉시 취합 요약 발송!
                distinct_channels = len(set(p.get('channel') for p in briefing_buffer))
                if (distinct_channels >= 2 and len(briefing_buffer) >= 2) or collection_duration >= 180 or len(briefing_buffer) >= 4:
                    # ── [지능형 중복 배제: 최근 3시간 내 이미 브리핑된 글과 유사한 글 필터링] ──
                    recent_briefed = briefing_state.get('recent_briefed_posts', [])
                    # 3시간(10800초) 지난 오래된 기록 정리
                    recent_briefed = [b for b in recent_briefed if isinstance(b, dict) and (now_agg - b.get('time', 0)) < 10800]
                    past_briefed_texts = [b.get('text', '') for b in recent_briefed]

                    # 이전에 이미 다룬 내용과 중복되지 않는 '진짜 신규 시황글'만 추출
                    novel_posts = []
                    for post in briefing_buffer:
                        p_txt = post.get('text', '')
                        if not _is_duplicate_content(p_txt, past_briefed_texts, threshold=0.45):
                            novel_posts.append(post)
                        else:
                            print(f"[{time.strftime('%H:%M:%S')}] ⏭️ [이전 브리핑 중복 배제] 이미 요약된 시황 스킵: {p_txt[:35]}...")

                    if not novel_posts:
                        print(f"[{time.strftime('%H:%M:%S')}] ℹ️ [스마트 정리] 3분간 모인 글들이 이전 브리핑과 동일 내용이므로 재발송 스킵")
                        briefing_buffer.clear()
                        buffer_first_added_ts = None
                    else:
                        # ── [취합 브리핑 품질 및 심야 보호 안전망] ──
                        from datetime import datetime as _dt_agg, timezone as _tz_agg, timedelta as _td_agg
                        _kst_now = _dt_agg.now(_tz_agg(_td_agg(hours=9)))
                        _cur_hour = _kst_now.hour
                        is_late_night = (_cur_hour >= 23 or _cur_hour < 7)

                        total_chars = sum(len(p.get('text', '')) for p in novel_posts)
                        # 1. 1건 단독이고 80자 미만의 단순 단문 메모/껍데기는 취합 브리핑으로 발송 금지
                        if len(novel_posts) == 1 and total_chars < 80:
                            print(f"[{time.strftime('%H:%M:%S')}] ℹ️ [단문 메모 제외] 1건 단독({total_chars}자)은 취합 브리핑 대상이 아니므로 버퍼에서 정리합니다: {novel_posts[0].get('text', '')[:30]}...")
                            briefing_buffer.clear()
                            buffer_first_added_ts = None
                            continue

                        # 2. 심야 시간대(23시~07시)에는 120자 이상의 글로벌 핵심 매크로가 아니면 발송 차단
                        if is_late_night and total_chars < 120:
                            print(f"[{time.strftime('%H:%M:%S')}] 🌙 [심야 수면 보호] 심야({_cur_hour}시) 단문 시황은 발송하지 않고 인텔리전스 풀에만 보관합니다.")
                            briefing_buffer.clear()
                            buffer_first_added_ts = None
                            continue

                        try:
                            agg_ok = send_aggregated_channel_briefing(
                                posts=novel_posts,
                                token=token,
                                chat_id=chat_id
                            )
                            if agg_ok:
                                ch_count = len(set(p['channel'] for p in novel_posts))
                                print(f"[{time.strftime('%H:%M:%S')}] 📋 [3분 통합 취합 발송 완료] {ch_count}개 채널 {len(novel_posts)}개 신규 시황글 Gemini 통합 요약 전송!")
                                for p in novel_posts:
                                    recent_briefed.append({
                                        'time': now_agg,
                                        'text': p.get('text', '')[:300],
                                        'channel': p.get('channel', '')
                                    })
                                briefing_state['recent_briefed_posts'] = recent_briefed[-40:]
                                with open(state_file, 'w', encoding='utf-8') as sf:
                                    json.dump(briefing_state, sf, ensure_ascii=False, indent=2)

                                briefing_buffer.clear()
                                buffer_first_added_ts = None
                        except Exception as agg_ex:
                            print(f"DEBUG: send_aggregated_channel_briefing error: {agg_ex}")

        except Exception as scan_err:
            print(f"[scanner] 루프 오류: {scan_err!r}")   # [수정] 예외 삼킴 제거

        time.sleep(60) # 60초 주기 반복


def _run_intraday_supply_collector():
    """정규장(평일 09:00~15:35) 동안 60초 주기로 네이버 실시간 외인/개인/기관 수급을 수집하여
    data/df_supply_intraday.csv 및 df_supply_intraday_session.csv에 촘촘하게 누적 적재.
    (대시보드 브라우저를 켜두지 않아도 1분 단위 실시간 수급 곡선이 완벽하게 생성됨)
    """
    import urllib.request
    from datetime import datetime, timezone, timedelta
    _KST = timezone(timedelta(hours=9))
    headers = {'User-Agent': 'Mozilla/5.0'}

    time.sleep(5)  # 메인 봇 초기화 대기
    print("📊 [실시간 데몬] 장중 정규 수급(외인/개인/기관) 60초 누적 수집기 가동")

    while True:
        try:
            now_dt = datetime.now(_KST)
            weekday = now_dt.weekday()
            hm = now_dt.hour * 100 + now_dt.minute

            # 평일 개장일 09:00 ~ 15:35 사이에만 동작 (주말 및 법정 공휴일 완전 차단)
            from telegram_notifier import is_krx_market_open_day
            if is_krx_market_open_day() and 900 <= hm <= 1535:
                today_str = now_dt.strftime('%Y%m%d')
                time_str = now_dt.strftime('%H:%M')

                for mkt_code, mkt_name in [('KOSPI', '코스피'), ('KOSDAQ', '코스닥')]:
                    try:
                        u = f"https://m.stock.naver.com/api/index/{mkt_code}/trend"
                        req = urllib.request.Request(u, headers=headers)
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            d = json.loads(resp.read().decode('utf-8'))
                            f_v = int(str(d.get('foreignValue', '0')).replace(',', '').replace('+', ''))
                            p_v = int(str(d.get('personalValue', '0')).replace(',', '').replace('+', ''))
                            i_v = int(str(d.get('institutionalValue', '0')).replace(',', '').replace('+', ''))

                            # 0이 아닌 유효한 수급 데이터일 때만 적재
                            if abs(f_v) + abs(p_v) + abs(i_v) > 0:
                                p_file = os.path.join(CURRENT_DIR, 'data', 'df_supply_intraday.csv')
                                p_sess = os.path.join(CURRENT_DIR, 'data', 'df_supply_intraday_session.csv')
                                
                                new_entry = {
                                    'Date': today_str,
                                    'Time': time_str,
                                    'Market': mkt_name,
                                    'Foreign_Net': f_v,
                                    'Individual_Net': p_v,
                                    'Institutional_Net': i_v
                                }
                                for target_p in [p_file, p_sess]:
                                    df_cur = pd.DataFrame()
                                    if os.path.exists(target_p):
                                        try:
                                            df_cur = pd.read_csv(target_p)
                                        except Exception:
                                            pass
                                    
                                    # 같은 날짜/시간/시장 중복 방지
                                    if not df_cur.empty and 'Date' in df_cur.columns and 'Time' in df_cur.columns and 'Market' in df_cur.columns:
                                        df_cur = df_cur[~((df_cur['Date'].astype(str) == today_str) & 
                                                          (df_cur['Time'] == time_str) & 
                                                          (df_cur['Market'] == mkt_name))]
                                        df_cur = pd.concat([df_cur, pd.DataFrame([new_entry])], ignore_index=True)
                                    else:
                                        df_cur = pd.DataFrame([new_entry])
                                    
                                    # 최근 3일치만 보관
                                    if 'Date' in df_cur.columns:
                                        u_dates = sorted(df_cur['Date'].astype(str).unique())
                                        if len(u_dates) > 3:
                                            df_cur = df_cur[df_cur['Date'].astype(str).isin(u_dates[-3:])]

                                    df_cur.to_csv(target_p, index=False, encoding='utf-8-sig')
                    except Exception:
                        pass
        except Exception:
            pass

        time.sleep(60)


def _run_desk_schedule_dispatcher(token: str, chat_id: str):
    """
    호두감자 스타일 24시간 실전 기관급 데스크 브리핑 자동 스케줄러.
    평일 정해진 시각(07:00, 08:00, 09:32, 10:20, 12:00, 17:00, 17:33, 18:20, 20:30)에
    텔레그램으로 검증된 브리핑을 100% 자동 발송.
    """
    from datetime import datetime, timezone, timedelta
    from telegram_notifier import (
        is_krx_market_open_day,
        notify_desk_us_closing_0700,
        notify_morning_briefing,
        notify_desk_kr_opening_0932,
        notify_desk_kr_top5_1020,
        notify_desk_kr_midday_1200,
        notify_desk_kr_closing_1700,
        notify_desk_top5_picks_1733,
        notify_desk_verified_conditions_1820,
        notify_desk_us_premarket_2030,
    )
    _KST = timezone(timedelta(hours=9))
    sent_slots = set()
    time.sleep(10)  # 초기 안정화 대기
    print("⏰ [실시간 데몬] THE DESK 24시간 정규 브리핑 스케줄러 가동")

    while True:
        try:
            now_dt = datetime.now(_KST)
            today_str = now_dt.strftime('%Y%m%d')
            weekday = now_dt.weekday()
            hm = now_dt.hour * 100 + now_dt.minute

            # 날짜 바뀌면 슬롯 초기화
            cur_slots_today = {s for s in sent_slots if s.startswith(today_str)}
            sent_slots = cur_slots_today

            # 평일 개장일 기준 동작
            if weekday < 5 and is_krx_market_open_day():
                # 1. [07:00] 🇺🇸 미장 마감 & 데일리 보드
                slot_0700 = f"{today_str}_0700"
                if 700 <= hm <= 710 and slot_0700 not in sent_slots:
                    notify_desk_us_closing_0700(token, chat_id)
                    sent_slots.add(slot_0700)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [07:00] 미장 마감 브리핑 발송 완료")

                # 2. [08:00] 🌅 NXT 프리마켓 & 보유종목 시초가 처방전
                slot_0800 = f"{today_str}_0800"
                if 800 <= hm <= 810 and slot_0800 not in sent_slots:
                    notify_morning_briefing(token, chat_id)
                    sent_slots.add(slot_0800)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [08:00] 국장 선행 & 포트폴리오 처방 발송 완료")

                # 3. [09:32] 🔔 국장 개장 30분 흐름
                slot_0932 = f"{today_str}_0932"
                if 932 <= hm <= 942 and slot_0932 not in sent_slots:
                    notify_desk_kr_opening_0932(token, chat_id)
                    sent_slots.add(slot_0932)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [09:32] 국장 개장 30분 브리핑 발송 완료")

                # 4. [10:20] 🎯 THE DESK 관심/보유 TOP 5 장중 체크
                slot_1020 = f"{today_str}_1020"
                if 1020 <= hm <= 1030 and slot_1020 not in sent_slots:
                    notify_desk_kr_top5_1020(token, chat_id)
                    sent_slots.add(slot_1020)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [10:20] 관심/보유 TOP 5 점검 발송 완료")

                # 5. [12:00] ☀️ 국장 오후 중간 점검
                slot_1200 = f"{today_str}_1200"
                if 1200 <= hm <= 1210 and slot_1200 not in sent_slots:
                    notify_desk_kr_midday_1200(token, chat_id)
                    sent_slots.add(slot_1200)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [12:00] 국장 오후 중간 점검 발송 완료")

                # 6. [17:00] 🌙 국내 증시 마감 요약
                slot_1700 = f"{today_str}_1700"
                if 1700 <= hm <= 1710 and slot_1700 not in sent_slots:
                    notify_desk_kr_closing_1700(token, chat_id)
                    sent_slots.add(slot_1700)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [17:00] 국내 증시 마감 요약 발송 완료")

                # 7. [17:33] 🎯 오늘의 관심 종목 5선
                slot_1733 = f"{today_str}_1733"
                if 1733 <= hm <= 1743 and slot_1733 not in sent_slots:
                    notify_desk_top5_picks_1733(token, chat_id)
                    sent_slots.add(slot_1733)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [17:33] 오늘의 관심 종목 5 발송 완료")

                # 8. [18:20] 📋 검증된 조건 해당 종목
                slot_1820 = f"{today_str}_1820"
                if 1820 <= hm <= 1830 and slot_1820 not in sent_slots:
                    notify_desk_verified_conditions_1820(token, chat_id)
                    sent_slots.add(slot_1820)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [18:20] 검증 조건 종목 발송 완료")

                # 9. [20:30] 🌙 미장 개장 전 확인 5가지
                slot_2030 = f"{today_str}_2030"
                if 2030 <= hm <= 2040 and slot_2030 not in sent_slots:
                    notify_desk_us_premarket_2030(token, chat_id)
                    sent_slots.add(slot_2030)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [20:30] 미장 개장 전 확인 5가지 발송 완료")

            # ── 10. [토요일 18:00] 📊 THE DESK 주간 결산 및 차주 일정 총정리 ──
            elif weekday == 5:
                slot_sat1800 = f"{today_str}_sat1800"
                from telegram_notifier import notify_desk_saturday_weekly_review
                if 1800 <= hm <= 1830 and slot_sat1800 not in sent_slots:
                    notify_desk_saturday_weekly_review(token, chat_id)
                    sent_slots.add(slot_sat1800)
                    print(f"[{now_dt.strftime('%H:%M:%S')}] ✅ [토요일 18:00] THE DESK 주간 결산 발송 완료")

        except Exception as sc_err:
            print(f"DEBUG: desk scheduler error: {sc_err}")

        time.sleep(30)


def _load_portfolio_safely() -> dict:
    p = os.path.join(CURRENT_DIR, 'data', 'my_portfolio.json')
    if os.path.exists(p):
        try:
            with open(p, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def standalone_context_fn(query_type: str, code: str = None, **kwargs):
    try:
        if query_type == 'portfolio':
            port = _load_portfolio_safely()
            df_m = _load_csv_safely('df_full_market.csv')
            items = []
            tot_eval = 0
            tot_entry = 0
            for c_code, info in port.items():
                ep = float(info.get('entry_price', 0))
                qty = float(info.get('qty', 0))
                cur_p = ep
                if not df_m.empty and 'Code' in df_m.columns:
                    m = df_m[df_m['Code'].astype(str).str.zfill(6) == str(c_code).zfill(6)]
                    if not m.empty:
                        cur_p = float(m.iloc[0]['Close'])
                pnl_pct = ((cur_p - ep) / ep * 100) if ep > 0 else 0
                tot_entry += ep * qty
                tot_eval += cur_p * qty
                items.append({
                    'name': info.get('name', c_code),
                    'cur_price': cur_p,
                    'pnl_pct': pnl_pct
                })
            tot_pnl = tot_eval - tot_entry
            tot_pct = (tot_pnl / tot_entry * 100) if tot_entry > 0 else 0
            return {'items': items, 'tot_eval': tot_eval, 'tot_pnl': tot_pnl, 'tot_pct': tot_pct}

        elif query_type == 'quant_top':
            df_q = _load_csv_safely('df_quant_final.csv')
            df_m = _load_csv_safely('df_full_market.csv')
            if df_q.empty:
                return []
            if 'Total_Score' in df_q.columns:
                m_s = df_q['Total_Score'].mean()
                s_s = df_q['Total_Score'].std()
                if s_s > 0:
                    df_q['Total_Score_Adj'] = ((df_q['Total_Score'] - m_s) / s_s * 25.0 + 50.0).clip(0, 100).round(1)
                else:
                    df_q['Total_Score_Adj'] = df_q['Total_Score']
            
            keywords = ['KODEX', 'TIGER', 'ACE', 'KBSTAR', 'SOL', 'ARIRANG', 'HANARO', 'KOSEF', 'PLUS', 'TIMEFOLIO', '스팩', 'ETN', '선물', '인버스', '레버리지']
            df_q = df_q[~df_q['Name'].astype(str).str.contains('|'.join(keywords), case=False, regex=True)].copy()
            df_q['Code'] = df_q['Code'].astype(str).str.split('.').str[0].str.zfill(6)
            if not df_m.empty and 'Code' in df_m.columns:
                df_m['Code'] = df_m['Code'].astype(str).str.zfill(6)
                df_q = df_q.drop(columns=['Close', 'ChagesRatio', 'Amount'], errors='ignore')
                df_q = df_q.merge(df_m[['Code', 'Close', 'ChagesRatio', 'Amount']], on='Code', how='left')
            
            top_sub = df_q.sort_values(['Total_Score_Adj', 'Amount'], ascending=[False, False]).head(3)
            results = []
            for _, r in top_sub.iterrows():
                results.append({
                    'code': str(r['Code']).zfill(6),
                    'name': str(r.get('Name', '')),
                    'score': float(r.get('Total_Score_Adj', r.get('Total_Score', 0))),
                    'price': float(r.get('Close', 0)),
                    'chg': float(r.get('ChagesRatio', 0))
                })
            return results

        elif query_type == 'stock_chart':
            target_code = str(code or kwargs.get('code', '')).zfill(6)
            if target_code:
                df_c = fetch_stock_chart_df(target_code)
                if df_c is not None and not df_c.empty:
                    return df_c

        elif query_type == 'market':
            ks_c = 2680.50
            ks_chg = 0.0
            try:
                import requests
                r_ks = requests.get("https://polling.finance.naver.com/api/realtime/domestic/index/KOSPI", headers={'User-Agent': 'Mozilla/5.0'}, timeout=1.5)
                if r_ks.status_code == 200:
                    d = r_ks.json().get('datas', [{}])[0]
                    ks_c = float(str(d.get('closePrice', '2680.5')).replace(',', ''))
                    ks_chg = float(d.get('fluctuationsRatio', 0))
            except Exception:
                df_m = _load_csv_safely('df_market_summary.csv')
                if not df_m.empty and 'Close' in df_m.columns:
                    ks_c = float(df_m.iloc[0]['Close'])
            return {
                'kospi_close': ks_c,
                'kospi_chg': ks_chg,
                'b_ma5': 14.5 if ks_chg >= 0 else 8.0,
                'b_status': '🟢 수급 안정 지지세' if ks_chg >= 0 else '🟡 단기 매물 소화',
                'stock_ratio': 70 if ks_chg >= 0 else 40,
                'cash_ratio': 30 if ks_chg >= 0 else 60
            }

    except Exception as ex:
        print(f'DEBUG: Standalone context error: {redact_secrets(ex)}')
    return {}

def run_standalone_bot():
    token, default_chat = _load_secrets()
    owner_chat_id = str(default_chat or '').strip()
    last_update_id = 0

    print('=' * 60)
    print('🚀 [GD 3.0] 텔레그램 양방향 스마트 비서 데몬 가동 시작')
    print('🤖 Bot Token: 설정됨 (값 미출력)')
    print(f'👤 Master Chat ID: {default_chat}')
    print('💡 대표님의 버튼 입력 대기 중 (/포트, /추천, /시장, /도움말, 종목명 등)...')
    print('=' * 60)

    # 1. 외부 채널(엘리트강사/트레이딩스핀) 60초 주기 실시간 감시 스레드 시작
    threading.Thread(
        target=_run_external_channels_scanner,
        args=(token, default_chat),
        daemon=True
    ).start()

    # 2. 정규장(09:00~15:35) 외인/개인/기관 실시간 수급 60초 누적 수집기 스레드 시작
    threading.Thread(
        target=_run_intraday_supply_collector,
        daemon=True
    ).start()

    # 3. 호두감자 벤치마킹 24시간 실전 기관급 데스크 브리핑 스케줄러 스레드 시작
    threading.Thread(
        target=_run_desk_schedule_dispatcher,
        args=(token, default_chat),
        daemon=True
    ).start()

    while True:
        try:
            url = f'https://api.telegram.org/bot{token}/getUpdates?offset={last_update_id + 1}&timeout=5'
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=10) as resp:
                res = json.loads(resp.read().decode('utf-8'))
                if res.get('ok') and res.get('result'):
                    for upd in res['result']:
                        upd_id = upd.get('update_id', 0)
                        last_update_id = max(last_update_id, upd_id)

                        msg = upd.get('message', {})
                        chat = msg.get('chat', {})
                        sender_id = str(chat.get('id', ''))
                        text = msg.get('text', '')

                        cb = upd.get('callback_query')
                        is_cb = bool(cb)
                        if cb:
                            # ── [중요] 응답 대상 chat_id 결정:
                            # callback_query.message.chat.id = 버튼이 있는 채팅방 ID (그룹/개인 모두 대응)
                            # callback_query.from.id = 버튼 누른 사람의 개인 ID (개인 채팅방 전용)
                            cb_msg = cb.get('message', {})
                            cb_chat_id = str(cb_msg.get('chat', {}).get('id', ''))
                            cb_from_id = str(cb.get('from', {}).get('id', ''))
                            # 보안: 등록된 대표 채팅/사용자 ID만 버튼 명령 허용
                            if owner_chat_id and owner_chat_id not in (cb_chat_id, cb_from_id):
                                print(f'[{time.strftime("%H:%M:%S")}] 🚫 미등록 사용자 [{cb_from_id or cb_chat_id}] 버튼 차단')
                                continue
                            # 채팅방 ID 우선 사용 (없으면 개인 ID 폴백)
                            sender_id = cb_chat_id or cb_from_id or sender_id
                            text = cb.get('data', text)
                            cb_id = cb.get('id')

                            # ── 버튼 클릭 즉시 "로딩 중" 응답 (텔레그램 스피너 해제) ──
                            if cb_id:
                                try:
                                    loading_text = ""
                                    if text and text.startswith('ai_'):
                                        loading_text = "⏳ AI 실시간 진단 준비 중..."
                                    ack_url = (
                                        f'https://api.telegram.org/bot{token}/answerCallbackQuery'
                                        f'?callback_query_id={cb_id}'
                                        + (f'&text={urllib.parse.quote(loading_text)}&show_alert=false' if loading_text else '')
                                    )
                                    urllib.request.urlopen(
                                        urllib.request.Request(ack_url, headers={'User-Agent': 'Mozilla/5.0'}),
                                        timeout=3
                                    )
                                except Exception:
                                    pass

                            # 버튼 종류별 명확한 수신 로그
                            try:
                                if text and text.startswith('ai_'):
                                    stock_code = text.replace('ai_', '').zfill(6)
                                    print(f'[{time.strftime("%H:%M:%S")}] 🤖 [AI 실시간 진단 버튼] 종목코드={stock_code} | chat_id={sender_id}')
                                else:
                                    safe_t = text.encode('ascii', 'replace').decode('ascii') if text else ''
                                    print(f'[{time.strftime("%H:%M:%S")}] 🔘 [버튼 콜백] [{sender_id}]: {safe_t}')
                            except Exception:
                                pass

                        if text and sender_id:
                            # 보안: 일반 메시지도 등록된 대표 채팅 ID만 허용
                            if not is_cb and owner_chat_id and sender_id != owner_chat_id:
                                print(f'[{time.strftime("%H:%M:%S")}] 🚫 미등록 사용자 [{sender_id}] 명령 차단')
                                continue
                            if not upd.get('callback_query'):  # 일반 메시지 로그 (콜백은 위에서 처리)
                                try:
                                    safe_t = text.encode('ascii', 'replace').decode('ascii')
                                    print(f'[{time.strftime("%H:%M:%S")}] 📩 수신 [{sender_id}]: {safe_t}')
                                except Exception:
                                    pass

                            try:
                                process_incoming_command(
                                    token=token,
                                    chat_id=sender_id,
                                    cmd_text=text,
                                    context_fn=standalone_context_fn
                                )
                            except Exception as cmd_err:
                                # 처리 중 에러 발생 시 사용자에게 반드시 피드백 (무반응 방지)
                                try:
                                    err_url = (
                                        f'https://api.telegram.org/bot{token}/sendMessage'
                                        f'?chat_id={sender_id}'
                                        f'&text={urllib.parse.quote(f"⚠️ 처리 중 오류가 발생했습니다: {str(cmd_err)[:100]}")}'
                                    )
                                    urllib.request.urlopen(
                                        urllib.request.Request(err_url, headers={'User-Agent': 'Mozilla/5.0'}),
                                        timeout=3
                                    )
                                except Exception:
                                    pass
                                print(f'[{time.strftime("%H:%M:%S")}] ❌ process_incoming_command 오류: {cmd_err!r}')
        except Exception as e:
            try:
                print(f'[{time.strftime("%H:%M:%S")}] ⚠️ 폴링 대기 중... ({redact_secrets(e)})')
            except Exception:
                pass
            time.sleep(2)
        time.sleep(1)

if __name__ == '__main__':
    run_standalone_bot()
