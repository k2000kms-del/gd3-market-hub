# 외부 스케줄러 연동 (정시 발송 보장)

깃허브 내장 `schedule` 크론은 큐가 밀리면 수십 분~수 시간 지연되거나 **아예 누락**됩니다.
(2026-12-16 실측: 5분 크론 하루 288회 예정 → 실제 4회 실행)

그래서 아래 두 가지를 함께 씁니다.

1. **부하 감축**: 수집·폴링 크론을 5분 → 10분으로 조정 (적용 완료)
2. **외부 트리거**: cron-job.org 같은 외부 스케줄러가 정시에 GitHub API로 워크플로를 직접 실행

---

## 1. GitHub 토큰 준비

1. https://github.com/settings/personal-access-tokens/new 접속
2. **Fine-grained token** 생성
   - Repository access: `k2000kms-del/gd3-market-hub` 만 선택
   - Permissions → Repository permissions → **Actions: Read and write**
   - Expiration: 1년(또는 원하는 기간)
3. 생성된 토큰(`github_pat_...`)을 복사해 둡니다. **외부에 노출하지 마세요.**

> ⚠️ 기존 `ghp_...` 토큰이 이 PC의 `.git/logs/HEAD` 에 평문으로 남아 있습니다.
> GitHub → Settings → Developer settings → Tokens 에서 해당 토큰을 **폐기(Revoke)** 하고
> 위 절차로 새 토큰을 쓰는 것을 권장합니다.

---

## 2. cron-job.org 설정

사이트: https://cron-job.org (무료, 작업 50개까지)

작업 1개당 설정값은 아래와 같습니다.

| 항목 | 값 |
|---|---|
| URL | `https://api.github.com/repos/k2000kms-del/gd3-market-hub/actions/workflows/scheduled_briefings.yml/dispatches` |
| 실행 방식 | `POST` |
| Headers | `Authorization: token <발급받은 토큰>`<br>`Accept: application/vnd.github+json`<br>`Content-Type: application/json`<br>`User-Agent: gd3-scheduler` |
| Body | `{"ref":"main","inputs":{"mode":"auto"}}` |
| 실행 시각 | 아래 표의 KST 시각 |
| 타임존 | Asia/Seoul |

`mode`는 `auto`로 두면 **그 시각에 해당하는 브리핑만** 나갑니다(발송 이력은 저장소 상태 파일로 중복 차단).

### 등록할 시각 (KST, 평일)

| 시각 | 브리핑 |
|---|---|
| 07:00 | 미장 마감 |
| 07:40 | 장전 모닝 |
| 09:33 | 국장 개장 30분 |
| 10:20 | KR TOP5 |
| 12:00 | 국장 오후 점검 |
| 15:40 | 장마감 결산 |
| 17:00 | 국내 마감 요약 |
| 17:33 | 관심종목 TOP5 |
| 18:20 | 검증된 조건 종목 |
| 20:30 | 미장 개장 전 확인 |

토요일: **18:00** 주간 결산 / 일요일: **09:00** 주말 브리핑

> 시각은 정확히 맞출 필요 없습니다. 각 브리핑마다 넉넉한 허용 구간(예: 07:00 브리핑은 06:45~09:05)이
> 있어 몇 분 늦어도 정상 발송됩니다.

---

## 3. 수동 테스트

```bash
curl -X POST \
  -H "Authorization: token <토큰>" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/k2000kms-del/gd3-market-hub/actions/workflows/scheduled_briefings.yml/dispatches \
  -d '{"ref":"main","inputs":{"mode":"kr-open"}}'
```

`mode` 값: `auto, morning, us-closing, kr-open, kr-top5, kr-midday, closing, top5, conditions, premarket, weekly`

GitHub 웹에서도 가능합니다:
Actions → **Scheduled Market Briefings** → Run workflow → 모드 선택 → Run

---

## 4. 정상 동작 확인

- 저장소의 `data/last_briefing_state.json` 에 `last_desk_0700_date`, `last_morning_date`, `last_closing_date` 등이
  당일 날짜(`20261216` 형식)로 갱신되면 실제 발송된 것입니다.
- 텔레그램에는 **카드뉴스 앨범 → 본문 텍스트** 순서로 도착합니다.
- 카드가 안 오고 텍스트만 오면 CI 로그에서 `DEBUG: 카드뉴스` 줄을 확인하세요(폰트/Pillow 문제).
