# GD3 Market Hub (AI 트레이딩 & 실시간 시장 대시보드)

이 문서는 Antigravity 에이전트가 본 프로젝트를 완벽히 이해하고 유지보수할 수 있도록 작성된 프로젝트 지침서입니다.

## 1. 프로젝트 주요 기능
1. **Streamlit 인터랙티브 대시보드 (pp.py)**:
   - 실시간 시장 지수 및 볼린저 밴드 에너지 진단
   - Panel 1: 외국인/기관 실시간 수급 포착 (Diverging Bar Chart)
   - Panel 2: 보정 Quant Buy TOP 10 랭킹 (불트랩 페널티 적용)
   - Panel 3: 개별 종목 심층 캔들 차트, 세력 수급 가속도, 스마트 매매 판정
   - Panel 4: 포트폴리오 관리 테이블 (24시간 네이버 실시간 체결가/수익률 계산)
   - Panel 5: Gemini AI 비동기 맞춤 종목 브리핑
2. **텔레그램 알림 시스템 (	elegram_notifier.py, 	elegram_bot_daemon.py)**:
   - 24시간 원터치 인라인 버튼: [내포트폴리오], [퀀트top3추천], [시장에너지진단]
   - 긴급 사이드카 / 서킷브레이커 / VI 발동 즉시 경보
   - 다중 텔레그램 채널 수신 정보 AI 교차 취합 및 중복 제거 브리핑
   - 모닝 브리핑 (08:30) 및 장마감 브리핑 (15:40)

## 2. 핵심 파일 구조
- pp.py: 메인 대시보드 (Streamlit 애플리케이션)
- streamlit_app/app.py: Streamlit Cloud 배포용 미러링 파일 (pp.py 수정 시 반드시 동기화)
- 	elegram_bot_daemon.py: 텔레그램 봇 폴링 및 채널 메시지 수집 데몬
- 	elegram_notifier.py: 메시지/차트 발송 엔진 및 네이버 실시간 시세 API (etch_realtime_stock_info)
- chart_image_generator.py: 텔레그램 발송용 캔들 차트 이미지 생성
- desk_cards.py: 브리핑 본문을 1080×1080 카드뉴스 슬라이드로 렌더 (Pillow + 한글폰트 필요)
  - 발송 순서: 카드 앨범 → 본문 텍스트. 1장이면 단일 사진, 2~10장이면 앨범
  - Pillow 미설치·렌더 실패 시 텍스트만 발송. `DESK_CARDS=0` 환경변수로 카드 끄기 가능
  - 본문에 있는 문장만 카드로 옮긴다(새 수치 생성 금지)
- cloud_runner.py: GitHub Actions용 브리핑 오케스트레이터 (허용 시간대 게이트 + 상태 파일로 중복 방지)
- docs/external_scheduler_setup.md: 깃허브 크론 누락 대응 외부 스케줄러 연동 가이드
- data/my_portfolio.json: 등록된 보유 종목 포트폴리오 (코드, 매수가, 수량 등)
- data/df_full_market.csv: 시장 전체 종목 스냅샷 데이터
- data/df_quant_final.csv: 퀀트 스코어 스냅샷 데이터

## 3. 실행 명령어
- **대시보드 실행**: uv run streamlit run app.py (또는 
un_dashboard.bat)
- **텔레그램 봇 데몬 실행**: uv run python telegram_bot_daemon.py (또는 
un_telegram_daemon.bat)

## 4. 사용자 규칙
- 모든 대화와 주석은 한국어로 작성.
- 패키지 설치 시 반드시 사전 동의 획득.
- 기존 코드 스타일 무조건 유지.
- 대시보드 및 봇의 가격 표시는 네이버 실시간 시세 API(etch_realtime_stock_info) 1순위 유지.


## 5. 보안 규칙 (필수 — 토큰/로컬 내용 외부 노출 방지)
- 토큰·API 키·비밀번호를 응답, 도구 호출 인자, 셸 명령, 파일에 평문으로 쓰지 않는다.
- `.streamlit/secrets.toml`, `.env*`, `*.pem`, `*.key`, `.git/logs/*`, `.git/config`, `~/.ssh/*`, `~/.aws/*`, `~/.config/gh/*` 등 비밀 파일은 읽지 않는다. 필요하면 키 이름만 확인한다.
- GitHub 반영은 반드시 `python scripts/safe_push.py --files <경로...> -m "메시지"` 만 사용한다.
  - 토큰은 스크립트가 `.streamlit/secrets.toml`의 `GITHUB_TOKEN`(없으면 `GH_TOKEN` 환경변수)에서 내부적으로 읽으며 절대 출력하지 않는다.
  - `Authorization: token ...`, `GH_TOKEN=...`, URL에 토큰을 직접 적지 않는다. 토큰을 채팅/코드블록에 붙여넣지 않는다.
  - `safe_push.py`는 푸시 전 비밀값 패턴/비밀 파일 이름을 검사해 차단한다. 차단되면 우회하지 말고 사용자에게 경로만 보고한다.
- 비밀값이 포함된 파일/로그를 발견하면 값을 출력하지 말고 경로와 건수만 보고한다.
- 로컬 파일 내용은 도구 출력을 통해 외부 모델(DeepSeek 등) 컨텍스트로 전송됨을 전제로, 작업에 불필요한 민감 파일은 읽지 않는다.
- 비밀값이 채팅/로그에 노출된 적이 있으면 사용자에게 해당 토큰 폐기·재발급을 안내한다.
