"""GD3 Market Hub - 텔레그램 카드뉴스 렌더러 (Pillow 전용)

완성된 브리핑 본문 텍스트를 받아 정사각형(1080x1080) 카드 슬라이드 세트로 변환한다.
- Pillow 미설치/렌더 실패 시 빈 리스트를 반환하며, 호출측은 텍스트만 발송한다(예외 전파 없음).
- 본문에 없는 수치를 만들어 넣지 않는다. 텍스트에 있는 문장/수치만 카드로 옮긴다.
- 한글 글리프가 없는 폰트는 쓰지 않는다(☐ 두부 깨짐 방지). 없으면 카드 생략.
- 본문의 수치 줄을 자동 판별해 위젯으로 시각화한다:
    · 실측/지표 줄  → 좌우 방향 막대(상승 빨강 / 하락 파랑) + 등락 배지
    · 종목 나열 줄  → 칩 그리드 타일
    · 순위/보유 줄  → 랭킹 카드(번호 배지 + 종목명 + 메타 + 등락 배지)
    · '행동:' 줄    → 강조 콜아웃 박스
    · 그 외        → 불릿 텍스트(자동 줄바꿈)
"""

import io
import os
import re

# ── 브랜드 설정 (색/문구만 바꾸면 전체 카드에 반영) ──
BRAND = "GD3 MARKET HUB"
FOOTER = "출처: GD3 Market Hub · 정보 제공용 · 투자 권유 아님"

W, H = 1080, 1080

# ── 다크 터미널 테마 ──
COLOR_BG = (7, 11, 21)              # 바깥 배경
COLOR_CARD = (15, 22, 38)           # 카드 본체
COLOR_PANEL = (24, 35, 58)          # 위젯 패널
COLOR_PANEL2 = (32, 47, 78)         # 강조 패널
COLOR_LINE = (40, 55, 84)
COLOR_TEXT = (233, 239, 248)
COLOR_SUB = (140, 156, 180)
COLOR_MUTED = (98, 114, 140)
COLOR_UP = (255, 99, 99)            # 상승/플러스 (한국식 빨강)
COLOR_DOWN = (84, 156, 255)         # 하락/마이너스 (파랑)
COLOR_FLAT = (158, 170, 190)
COLOR_UP_BG = (78, 28, 38)
COLOR_DOWN_BG = (22, 42, 78)
COLOR_ACCENT = (255, 200, 70)       # 골드 포인트
COLOR_ACCENT_INK = (26, 33, 48)     # 골드 위 글자색
COLOR_WATERMARK = (26, 38, 62)

PAD_X = 56
CONTENT_W = W - PAD_X * 2           # 968
SEC_H = 58                          # 섹션 헤더 높이
BODY_LH = 32                        # 본문 줄 높이
BODY_BOTTOM = H - 96                # 본문 하한 (푸터 위)

_FONT_CACHE = {}
_HANGUL_CACHE = {}


def _renders_hangul(font) -> bool:
    """로드된 폰트가 한글을 실제 글자로 그리는지 확인 (두부 '☐' 판별)."""
    try:
        from PIL import Image, ImageDraw

        def _ink(ch):
            canvas = Image.new('L', (120, 120), 0)
            ImageDraw.Draw(canvas).text((6, 6), ch, font=font, fill=255)
            return canvas.tobytes()

        a, b = _ink('가'), _ink('각')
        return bool(a != b and any(a))
    except Exception:
        return False


def _hangul_ok(path: str) -> bool:
    """폰트 파일이 한글 글리프를 실제로 갖고 있는지 검사.

    한글 없는 폰트(DejaVu 등)로 그리면 모든 글자가 '☐'(두부)로 찍혀
    카드가 통째로 깨지므로, 미지원 폰트는 후보에서 아예 제외한다.
    """
    if path in _HANGUL_CACHE:
        return _HANGUL_CACHE[path]
    ok = False
    try:
        from PIL import ImageFont
        ok = _renders_hangul(ImageFont.truetype(path, 40))
    except Exception:
        ok = False
    _HANGUL_CACHE[path] = ok
    return ok


def _font(size: int, bold: bool = False):
    """한글 폰트 로드 (Windows 맑은고딕 → Linux 나눔고딕 순).

    한글을 지원하지 않는 폰트는 쓰지 않는다(깨진 카드 발송 방지). 없으면 None.
    """
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    from PIL import ImageFont
    candidates = [
        'C:/Windows/Fonts/malgunbd.ttf' if bold else 'C:/Windows/Fonts/malgun.ttf',
        '/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf' if bold else '/usr/share/fonts/truetype/nanum/NanumGothic.ttf',
        '/usr/share/fonts/truetype/nanum/NanumGothic.ttf',
        'C:/Windows/Fonts/NanumGothicBold.ttf' if bold else 'C:/Windows/Fonts/NanumGothic.ttf',
    ]
    font = None
    for p in candidates:
        if p and os.path.exists(p) and _hangul_ok(p):
            try:
                font = ImageFont.truetype(p, size)
                break
            except Exception:
                continue
    _FONT_CACHE[key] = font
    return font


# ── 텍스트 정리 ──
_EMOJI_RE = re.compile(
    '['
    '\U0001F000-\U0001FAFF'
    '\U00002600-\U000027BF'
    '\U00002300-\U000023FF'
    '\U00002900-\U0000297F'
    '\U00002B00-\U00002BFF'
    '\U0001F1E6-\U0001F1FF'
    '\U0000FE00-\U0000FE0F'
    '\U000020E3'
    '\U00003130-\U0000318F'
    ']+'
)
_TAG_RE = re.compile(r'</?[a-zA-Z][^>]{0,40}>')
_ENTITIES = [
    ('&amp;', '&'), ('&lt;', '<'), ('&gt;', '>'), ('&quot;', '"'),
    ('&#39;', "'"), ('&nbsp;', ' '),
]
_BULLETS = ('•', '·', '▪', '▶', '▸', '-', '*', '├', '└', 'ㄴ')


def _clean(line: str) -> str:
    s = _TAG_RE.sub('', line or '')
    for a, b in _ENTITIES:
        s = s.replace(a, b)
    s = _EMOJI_RE.sub('', s)
    # NanumGothic 미지원 글리프(두부 방지): ― ▫ ▪
    s = s.replace('\u2015', '').replace('\u25AB', '').replace('\u25AA', '')
    s = s.replace('\u200b', '').replace('\u200c', '').replace('\u200d', '')
    return s.strip()


def _is_rule(s: str) -> bool:
    core = s.replace(' ', '')
    return bool(core) and set(core) <= set('━──-—_=~')


def _is_bullet(s: str) -> bool:
    return s[:1] in _BULLETS


def _is_meta(s: str) -> bool:
    """카드 본문에서 빼야 하는 꼬리줄(기준 시각/출처/비고)."""
    if s.startswith('출처') or s.startswith('※'):
        return True
    if s.startswith('기준') and ('KST' in s or '종가' in s or '기준일' in s):
        return True
    return False


def _wrap(meas, text: str, font, max_w: float) -> list:
    """글자 단위 줄바꿈. 가능하면 공백에서 끊어 숫자/단위가 갈라지지 않게 한다."""
    out, cur = [], ''
    for ch in text:
        if ch == '\n':
            out.append(cur.rstrip())
            cur = ''
            continue
        if cur and meas.textlength(cur + ch, font=font) > max_w:
            cut = cur.rfind(' ')
            if cut > len(cur) * 0.45:
                out.append(cur[:cut].rstrip())
                cur = (cur[cut + 1:] + ch).lstrip()
            else:
                out.append(cur.rstrip())
                cur = ch.lstrip()
        else:
            cur += ch
    if cur.strip():
        out.append(cur.rstrip())
    return out or ['']


def _fit(meas, text: str, font, max_w: float) -> str:
    """한 줄에 안 들어가면 말줄임으로 잘라낸다."""
    text = text or ''
    if meas.textlength(text, font=font) <= max_w:
        return text
    out = text
    while out and meas.textlength(out + '…', font=font) > max_w:
        out = out[:-1]
    return (out + '…') if out else '…'


_DATE_PATTERNS = [
    re.compile(r'(\d{4}년\s*\d{1,2}월\s*\d{1,2}일\s*\([월화수목금토일]?\))'),
    re.compile(r'(\d{1,2}/\d{1,2}\s*\([월화수목금토일]?\))'),
    re.compile(r'(\d{1,2}/\d{1,2})'),
]


def _guess_date(text: str) -> str:
    for pat in _DATE_PATTERNS:
        m = pat.search(text or '')
        if m:
            return m.group(1).strip()
    return ''


def parse_message(text: str):
    """본문 텍스트 → (제목, 섹션 리스트). 섹션은 {'title','lines'}."""
    blocks, cur = [], []
    for raw in (text or '').split('\n'):
        line = _clean(raw)
        if not line:
            continue
        if _is_meta(line):
            continue
        if _is_rule(line):
            if cur:
                blocks.append(cur)
                cur = []
            continue
        cur.append(line)
    if cur:
        blocks.append(cur)

    if not blocks:
        return '', []

    title = blocks[0][0]
    rest = [b for b in blocks[1:] if b]
    # 첫 블록에 제목 외 줄이 남아 있으면 본문 블록으로 재편입
    if len(blocks[0]) > 1:
        rest.insert(0, blocks[0][1:])

    sections = []
    for block in rest:
        sec_title = ''
        body = []
        for line in block:
            if not sec_title and not _is_bullet(line) and len(line) <= 34:
                sec_title = line
                continue
            body.append(line.lstrip(''.join(_BULLETS) + ' '))
        if not sec_title and body and len(body[0]) <= 34 and len(body) > 1 and not _is_bullet(block[0]):
            sec_title, body = body[0], body[1:]
        body = [b for b in body if b.strip()]
        if sec_title or body:
            sections.append({'title': sec_title, 'lines': body})
    return title, sections


# ── 실측 수치 타일 추출 ──
_STAT_VALUE_RE = re.compile(r'^-?\d[\d,]*(?:\.\d+)?(?:%|p|원|달러|엔|억|조)?$')
_STAT_CHG_RE = re.compile(r'^[▲▼―]?[+\-]?\d{1,4}(?:\.\d+)?[%p]?$')
_STAT_UNIT_RE = re.compile(r'(?:%|p|원|달러|엔|억|조)$')


def _to_num(text: str) -> float:
    m = re.search(r'[+\-]?\d+(?:\.\d+)?', (text or '').replace(',', ''))
    try:
        return float(m.group(0)) if m else 0.0
    except Exception:
        return 0.0


def _extract_stats(sections, limit: int = 3):
    """'실측' 섹션에서 라벨/값/등락을 뽑아 상단 수치 타일로 승격한다(본문 수치 그대로)."""
    for si, sec in enumerate(sections):
        if '실측' not in (sec.get('title') or ''):
            continue
        out = []
        for li, ln in enumerate(sec.get('lines') or []):
            parts = ln.split()
            if len(parts) < 2:
                continue
            idxs = [i for i in range(1, len(parts)) if _STAT_VALUE_RE.match(parts[i])]
            if not idxs:
                continue
            pick = None
            for i in idxs:
                if '.' in parts[i] or ',' in parts[i] or _STAT_UNIT_RE.search(parts[i]):
                    pick = i
            if pick is None:
                pick = idxs[-1]
            label = ' '.join(parts[:pick]).strip().rstrip(':：')
            if not label or len(label) > 14:
                continue
            chg = ''.join(parts[pick + 1:]) if len(parts) > pick + 1 else ''
            if chg and not _STAT_CHG_RE.match(chg):
                chg = ''
            num = _to_num(chg) if chg else _to_num(parts[pick])
            out.append({'label': label, 'value': parts[pick], 'chg': chg,
                        'num': num, 'si': si, 'li': li})
            if len(out) >= limit:
                break
        return out
    return []


# ── 줄 종류 판별 (위젯) ──
_CHG_COLOR = lambda num: COLOR_UP if num > 0 else (COLOR_DOWN if num < 0 else COLOR_FLAT)


def _parse_metric(line: str):
    """'라벨 값 등락' 형태의 지표 줄 → 좌우 방향 막대 위젯용 데이터."""
    s = (line or '').strip()
    if not s or len(s) > 80:
        return None
    chg = ''
    rest = s
    m = re.search(r'\s*\(?\s*([▲▼―]?\s*[+\-]\d+(?:\.\d+)?\s*(?:%|p))\s*\)?\s*$', s)
    if m:
        chg = re.sub(r'\s+', '', m.group(1))
        rest = s[:m.start()].rstrip()
    value = ''
    label = rest
    if rest:
        mv = re.search(r'(?:^|\s)([+\-]?[$]?[\d,]+(?:\.\d+)?\s*(?:%|p|원|억|조|달러|엔)?)$', rest)
        if mv and any(ch.isdigit() for ch in mv.group(1)):
            value = mv.group(1).strip()
            label = rest[:mv.start()].rstrip()
    label = label.strip().rstrip(':：').strip()
    if not label or len(label) > 26:
        return None
    if label[0].isdigit() or '·' in label or ',' in label or '%' in label:
        return None
    if not chg and not value:
        return None
    # 값 없이 등락만 있는 줄은 라벨이 단순 토큰이어야 한다(문장 오판 방지)
    if chg and not value and (' ' in label or '(' in label):
        return None
    num = _to_num(chg) if chg else _to_num(value)
    return {'label': label, 'value': value, 'chg': chg, 'num': num}


def _parse_chips(line: str):
    """'이름 ▲+0.7%, 이름 ▼-0.5% ...' 나열 줄 → 칩 타일 그리드 데이터."""
    s = (line or '').strip()
    if not s or len(s) > 400:
        return None
    label = ''
    body = s
    for sep in (': ', '：'):
        if sep in s:
            head, tail = s.split(sep, 1)
            if 0 < len(head) <= 20 and tail.count('%') >= 2:
                label, body = head.strip(), tail.strip()
            break
    parts = [p.strip() for p in re.split(r'\s+·\s+|,\s+', body) if p.strip()]
    if len(parts) < 2:
        return None
    chips = []
    for p in parts:
        m = re.match(r'^(.+?)\s+([▲▼]?)\s*([+\-]\d+(?:\.\d+)?)\s*%$', p)
        if not m:
            return None
        name = m.group(1).strip()
        if not name or len(name) > 16:
            return None
        arrow = m.group(2) or ('▲' if m.group(3).startswith('+') else '▼')
        chg = f'{arrow}{m.group(3)}%'
        chips.append({'name': name, 'chg': chg, 'num': _to_num(chg)})
    return {'label': label, 'chips': chips}


def _parse_rank(line: str):
    """'1. 종목명 (코드) 가격 · 점수 · 등락' / '종목명 가격 등락 사유' → 랭킹 카드."""
    s = (line or '').strip()
    if not s or len(s) > 170:
        return None
    num = None
    body = s
    m = re.match(r'^(\d+)\.\s+(.+)$', s)
    if m:
        num = int(m.group(1))
        body = m.group(2).strip()
    if num is None:
        has_code = bool(re.search(r'\(\d{6}\)', body))
        if not (has_code or re.search(r'\d[\d,]*원', body)):
            return None
        if not (has_code or ('시초가' in body or '이탈' in body or '방어' in body)):
            return None
    mn = (re.match(r'^(.+?)\s*(?=\(\d{6}\))', body)
          or re.match(r'^(.+?)\s*(?=\d[\d,]*원)', body))
    if not mn:
        return None
    name = mn.group(1).strip()
    if not name or len(name) > 24 or any(ch.isdigit() for ch in name):
        return None
    rest = body[mn.end():].strip()
    chg = ''
    numval = 0.0
    mc = re.search(r'[▲▼]?\s*[+\-]\d+(?:\.\d+)?\s*%', rest)
    if mc:
        chg = re.sub(r'\s+', '', mc.group(0))
        numval = _to_num(chg)
        rest = (rest[:mc.start()] + ' ' + rest[mc.end():]).strip()
    meta = re.sub(r'\s+', ' ', rest).strip(' ·,')
    meta = meta.replace(' )', ')')
    return {'num': num, 'name': name, 'meta': meta, 'chg': chg,
            'numval': numval, 'kind': 'rank', 'h': 74}


def _build_section(meas, sec):
    """섹션 → 렌더 블록(타입별 행 + 높이 계산 완료)."""
    f_body = _font(21)
    f_call = _font(21, bold=True)
    title = sec.get('title') or ''
    lines = sec.get('lines') or []
    rows, metrics = [], []
    rank_auto = 0
    for ln in lines:
        if '행동' in ln and (':' in ln or '：' in ln) and len(ln) >= 12:
            wl = _wrap(meas, ln, f_call, CONTENT_W - 68)
            rows.append({'kind': 'callout', 'lines': wl, 'h': len(wl) * 32 + 36})
            continue
        rk = _parse_rank(ln)
        if rk:
            if rk['num'] is None:
                rank_auto += 1
                rk['num'] = rank_auto
            rows.append(rk)
            continue
        ch = _parse_chips(ln)
        if ch:
            items = ch['chips']
            for k in range(0, len(items), 2):
                row = {'kind': 'chips', 'items': items[k:k + 2], 'h': 54}
                if k == 0 and ch['label']:
                    row['label'] = ch['label']
                    row['h'] = 88
                rows.append(row)
            continue
        mt = _parse_metric(ln)
        if mt:
            row = {'kind': 'metric', 'item': mt, 'h': 46}
            rows.append(row)
            metrics.append(row)
            continue
        wl = _wrap(meas, ln, f_body, CONTENT_W - 44)
        rows.append({'kind': 'text', 'lines': wl, 'h': len(wl) * 32 + 6})
    if metrics:
        max_abs = max((abs(r['item']['num']) for r in metrics if r['item'].get('chg')), default=0)
        for r in metrics:
            r['max_abs'] = max_abs
    h = (SEC_H if title else 0) + sum(r['h'] for r in rows) + 8
    return {'title': title, 'rows': rows, 'h': h}



def _paginate(blocks, cap):
    """블록들을 페이지에 흘려 담는다. 공간이 모자라면 행 단위로 이어 붙인다."""
    pages, cur, used = [], [], 0
    for block in blocks:
        if block['h'] <= cap - used:
            cur.append(block)
            used += block['h']
            continue
        title = block.get('title') or ''
        rows = block.get('rows') or []
        cur_title = title
        i, first = 0, True
        while i < len(rows) or (first and not rows):
            hdr = SEC_H if cur_title else 0
            need = hdr + (rows[i]['h'] if i < len(rows) else 0)
            if cur and used + need > cap:
                pages.append(cur)
                cur, used = [], 0
                if cur_title and not cur_title.endswith('(계속)'):
                    cur_title = cur_title + ' (계속)'
                hdr = SEC_H if cur_title else 0
            piece = {'title': cur_title, 'rows': [], 'h': hdr}
            cur.append(piece)
            used += hdr
            first = False
            while i < len(rows) and used + rows[i]['h'] <= cap:
                piece['rows'].append(rows[i])
                piece['h'] += rows[i]['h']
                used += rows[i]['h']
                i += 1
            if i < len(rows) and not piece['rows']:
                # 한 행이 페이지보다 큰 예외 상황: 잘라내지 않고 그대로 담는다
                piece['rows'].append(rows[i])
                piece['h'] += rows[i]['h']
                used += rows[i]['h']
                i += 1
            if i < len(rows):
                pages.append(cur)
                cur, used = [], 0
                if cur_title and not cur_title.endswith('(계속)'):
                    cur_title = cur_title + ' (계속)'
    if cur:
        pages.append(cur)
    return pages or [[]]


# ── 레이아웃 계산 ──
def _layout(meas, headline, date_label, stats):
    f_head = _font(42, bold=True)
    lines = _wrap(meas, headline or BRAND, f_head, CONTENT_W - 8)[:3]
    y = 56
    brand_y = y
    y += 30 + 14
    date_y = None
    if date_label:
        date_y = y
        y += 34 + 12
    head_y = y
    y += len(lines) * 54 + 10
    accent_y = y
    y += 6 + 22
    stats_y = None
    if stats:
        stats_y = y
        y += 108 + 16
    return {'lines': lines, 'brand_y': brand_y, 'date_y': date_y,
            'head_y': head_y, 'accent_y': accent_y, 'stats_y': stats_y,
            'body_top': y}


# ── 그리기 ──
def _paste_watermark(im):
    try:
        from PIL import Image, ImageDraw
        S = 1800
        layer = Image.new('RGBA', (S, S), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        f = _font(70, bold=True)
        for i in range(5):
            for j in range(2):
                ld.text((70 + j * 640, 140 + i * 330), BRAND, font=f,
                        fill=COLOR_WATERMARK + (85,))
        layer = layer.rotate(24, resample=Image.BICUBIC, expand=False)
        crop = layer.crop(((S - W) // 2, (S - H) // 2, (S + W) // 2, (S + H) // 2))
        im.paste(crop, (0, 0), crop)
    except Exception:
        pass


def _draw_stats(d, y, stats):
    if not stats:
        return
    gap = 14
    n = len(stats)
    bw = (CONTENT_W - gap * (n - 1)) / n
    f_lab = _font(15)
    f_val = _font(26, bold=True)
    f_chg = _font(16, bold=True)
    max_abs = max((abs(s.get('num', 0)) for s in stats if s.get('chg')), default=0) or 1
    for i, st in enumerate(stats):
        x0 = PAD_X + i * (bw + gap)
        d.rounded_rectangle([x0, y, x0 + bw, y + 108], radius=20, fill=COLOR_PANEL)
        d.text((x0 + 18, y + 14), _fit(d, st['label'], f_lab, bw - 36),
               font=f_lab, fill=COLOR_SUB, anchor='la')
        d.text((x0 + 18, y + 36), _fit(d, st['value'], f_val, bw - 36),
               font=f_val, fill=COLOR_TEXT, anchor='la')
        chg = st.get('chg') or ''
        if chg:
            col = _CHG_COLOR(st.get('num', 0))
            d.text((x0 + 18, y + 74), chg, font=f_chg, fill=col, anchor='la')
            ratio = min(1.0, abs(st.get('num', 0)) / max_abs)
            track_w = bw - 36
            d.rounded_rectangle([x0 + 18, y + 96, x0 + 18 + track_w, y + 101],
                                radius=3, fill=COLOR_PANEL2)
            if ratio > 0.02:
                d.rounded_rectangle([x0 + 18, y + 96, x0 + 18 + track_w * ratio, y + 101],
                                    radius=3, fill=col)


def _draw_row(d, y, row):
    kind = row.get('kind')
    if kind == 'metric':
        it = row['item']
        cy = y + 22
        f_lab = _font(20, bold=True)
        f_val = _font(16)
        f_chg = _font(19, bold=True)
        chg = it.get('chg') or ''
        num = it.get('num', 0)
        col = _CHG_COLOR(num)
        d.text((PAD_X + 18, cy), _fit(d, it['label'], f_lab, 250),
               font=f_lab, fill=COLOR_TEXT, anchor='lm')
        if chg:
            if it.get('value'):
                d.text((PAD_X + 284, cy), _fit(d, it['value'], f_val, 170),
                       font=f_val, fill=COLOR_SUB, anchor='lm')
            bx0, bx1 = PAD_X + 496, PAD_X + 790
            cx = (bx0 + bx1) / 2
            half = (bx1 - bx0) / 2
            d.rounded_rectangle([bx0, cy - 5, bx1, cy + 5], radius=5, fill=COLOR_PANEL)
            max_abs = row.get('max_abs') or 0
            ratio = min(1.0, abs(num) / max_abs) if max_abs else 0
            if ratio > 0.02:
                w = half * ratio
                if num > 0:
                    d.rounded_rectangle([cx, cy - 5, cx + w, cy + 5], radius=5, fill=col)
                elif num < 0:
                    d.rounded_rectangle([cx - w, cy - 5, cx, cy + 5], radius=5, fill=col)
            d.text((W - PAD_X - 8, cy), chg, font=f_chg, fill=col, anchor='rm')
        else:
            if it.get('value'):
                d.text((W - PAD_X - 8, cy), it['value'], font=f_chg, fill=col, anchor='rm')
        d.line([PAD_X + 10, y + 45, W - PAD_X - 10, y + 45], fill=COLOR_LINE, width=1)
    elif kind == 'chips':
        gap = 12
        cw = (CONTENT_W - gap) / 2
        f_name = _font(18, bold=True)
        f_chg = _font(17, bold=True)
        off = 0
        if row.get('label'):
            d.rounded_rectangle([PAD_X + 14, y + 11, PAD_X + 20, y + 29], radius=3, fill=COLOR_ACCENT)
            d.text((PAD_X + 32, y + 20), row['label'], font=_font(19, bold=True),
                   fill=COLOR_ACCENT, anchor='lm')
            off = 34
        for i, it in enumerate(row.get('items') or []):
            x0 = PAD_X + i * (cw + gap)
            cy = y + off + 22
            d.rounded_rectangle([x0, y + off, x0 + cw, y + off + 44], radius=14, fill=COLOR_PANEL)
            d.text((x0 + 18, cy), _fit(d, it['name'], f_name, cw - 150),
                   font=f_name, fill=COLOR_TEXT, anchor='lm')
            d.text((x0 + cw - 16, cy), it['chg'], font=f_chg,
                   fill=_CHG_COLOR(it.get('num', 0)), anchor='rm')
    elif kind == 'rank':
        x0, x1 = PAD_X, W - PAD_X
        d.rounded_rectangle([x0, y, x1, y + 66], radius=16, fill=COLOR_PANEL)
        cy = y + 33
        d.rounded_rectangle([x0 + 14, cy - 17, x0 + 48, cy + 17], radius=10, fill=COLOR_ACCENT)
        d.text((x0 + 31, cy), str(row.get('num') or ''), font=_font(19, bold=True),
               fill=COLOR_ACCENT_INK, anchor='mm')
        chg = row.get('chg') or ''
        numval = row.get('numval', 0)
        chip_w = 0
        if chg:
            f_c = _font(18, bold=True)
            tw = d.textlength(chg, font=f_c)
            pw = tw + 28
            px1 = x1 - 16
            px0 = px1 - pw
            bg = COLOR_UP_BG if numval > 0 else (COLOR_DOWN_BG if numval < 0 else COLOR_PANEL2)
            d.rounded_rectangle([px0, cy - 16, px1, cy + 16], radius=10, fill=bg)
            d.text(((px0 + px1) / 2, cy), chg, font=f_c,
                   fill=_CHG_COLOR(numval), anchor='mm')
            chip_w = pw + 10
        name_x = x0 + 62
        name_max = x1 - 16 - chip_w - name_x - 8
        d.text((name_x, y + 22), _fit(d, row.get('name') or '', _font(24, bold=True), max(60, name_max)),
               font=_font(24, bold=True), fill=COLOR_TEXT, anchor='lm')
        if row.get('meta'):
            d.text((name_x, y + 47), _fit(d, row['meta'], _font(17), x1 - 20 - name_x),
                   font=_font(17), fill=COLOR_SUB, anchor='lm')
    elif kind == 'callout':
        lines = row.get('lines') or []
        h = row['h'] - 6
        d.rounded_rectangle([PAD_X, y, W - PAD_X, y + h], radius=16, fill=COLOR_PANEL2)
        d.rounded_rectangle([PAD_X, y, PAD_X + 8, y + h], radius=4, fill=COLOR_ACCENT)
        ty = y + 16
        f_call = _font(21, bold=True)
        for ln in lines:
            d.text((PAD_X + 28, ty + 16), ln, font=f_call, fill=COLOR_TEXT, anchor='lm')
            ty += 32
    else:  # text
        ty = y + 3
        f_body = _font(21)
        for i, ln in enumerate(row.get('lines') or []):
            if i == 0:
                d.ellipse([PAD_X + 14, ty + 11, PAD_X + 22, ty + 19], fill=COLOR_ACCENT)
            d.text((PAD_X + 34, ty + 16), ln, font=f_body, fill=COLOR_TEXT, anchor='lm')
            ty += 32


def _render_page(layout, blocks, page_no, total, brand, date_label, footer,
                 start_no, stats):
    from PIL import Image, ImageDraw
    im = Image.new('RGB', (W, H), COLOR_BG)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([28, 28, W - 28, H - 28], radius=36, fill=COLOR_CARD,
                        outline=COLOR_LINE, width=2)
    _paste_watermark(im)

    # 헤더: 브랜드 + 페이지 배지
    by = layout['brand_y']
    d.rounded_rectangle([PAD_X, by + 4, PAD_X + 16, by + 20], radius=5, fill=COLOR_ACCENT)
    d.text((PAD_X + 26, by + 12), brand, font=_font(21, bold=True),
           fill=COLOR_ACCENT, anchor='lm')
    badge = f'{page_no}/{total}'
    f_badge = _font(18, bold=True)
    bw = d.textlength(badge, font=f_badge) + 30
    bx1 = W - PAD_X
    d.rounded_rectangle([bx1 - bw, by, bx1, by + 28], radius=14, fill=COLOR_PANEL2)
    d.text((bx1 - bw / 2, by + 14), badge, font=f_badge, fill=COLOR_TEXT, anchor='mm')

    # 날짜 칩
    if date_label and layout.get('date_y') is not None:
        dy = layout['date_y']
        f_date = _font(18, bold=True)
        tw = d.textlength(date_label, font=f_date)
        d.rounded_rectangle([PAD_X, dy, PAD_X + tw + 28, dy + 34], radius=12, fill=COLOR_ACCENT)
        d.text((PAD_X + 14, dy + 17), date_label, font=f_date,
               fill=COLOR_ACCENT_INK, anchor='lm')

    # 헤드라인
    hy = layout['head_y']
    f_head = _font(42, bold=True)
    for ln in layout['lines']:
        d.text((PAD_X, hy + 27), ln, font=f_head, fill=COLOR_TEXT, anchor='lm')
        hy += 54
    ay = layout['accent_y']
    d.rounded_rectangle([PAD_X, ay, PAD_X + 72, ay + 6], radius=3, fill=COLOR_ACCENT)

    if stats:
        _draw_stats(d, layout['stats_y'], stats)

    y = layout['body_top']
    sec_no = start_no
    f_sec = _font(26, bold=True)
    for block in blocks:
        title = block.get('title') or ''
        if title:
            if title.endswith('(계속)'):
                d.text((PAD_X + 8, y + 24), title, font=_font(19, bold=True),
                       fill=COLOR_SUB, anchor='lm')
            else:
                d.rounded_rectangle([PAD_X, y + 4, PAD_X + 40, y + 44], radius=12, fill=COLOR_ACCENT)
                d.text((PAD_X + 20, y + 24), str(sec_no), font=_font(20, bold=True),
                       fill=COLOR_ACCENT_INK, anchor='mm')
                d.text((PAD_X + 56, y + 24), _fit(d, title, f_sec, CONTENT_W - 60),
                       font=f_sec, fill=COLOR_TEXT, anchor='lm')
                sec_no += 1
            y += SEC_H
        for row in block.get('rows') or []:
            _draw_row(d, y, row)
            y += row['h']
        y += 8

    # 푸터
    d.line([PAD_X, H - 74, W - PAD_X, H - 74], fill=COLOR_LINE, width=1)
    d.text((PAD_X, H - 52), footer, font=_font(14), fill=COLOR_MUTED, anchor='lm')

    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=92, optimize=True)
    buf.seek(0)
    return buf


def build_slides_from_text(text: str, brand: str = BRAND, date_label: str = None,
                           footer: str = FOOTER, max_slides: int = 10) -> list:
    """브리핑 본문 → 카드 슬라이드 리스트(BytesIO). 실패 시 빈 리스트."""
    try:
        from PIL import Image, ImageDraw  # noqa: F401
    except Exception as e:
        print(f'DEBUG: Pillow 미설치 → 카드뉴스 생략: {e}')
        return []
    if not _renders_hangul(_font(22)):
        print('DEBUG: 한글 지원 폰트 없음 → 카드뉴스 생략(텍스트만 발송). '
              'Linux는 fonts-nanum 설치 필요')
        return []
    try:
        title, sections = parse_message(text)
        if not sections:
            return []
        meas = ImageDraw.Draw(Image.new('RGB', (10, 10)))

        label = date_label if date_label is not None else _guess_date(text)
        head = title or brand
        if label and label in head:
            head = head.replace(label, '').strip(' ·-()[]')
        head = head or title or brand

        stats = _extract_stats(sections)
        if stats:
            drop = {(s['si'], s['li']) for s in stats}
            kept = []
            for si, sec in enumerate(sections):
                lines = [l for li, l in enumerate(sec.get('lines') or []) if (si, li) not in drop]
                if lines:
                    kept.append({'title': sec.get('title') or '', 'lines': lines})
            sections = kept

        layout = _layout(meas, head, label, stats)
        cap = BODY_BOTTOM - layout['body_top']
        blocks = [_build_section(meas, sec) for sec in sections]
        pages = [p for p in _paginate(blocks, cap) if p][:max_slides]
        if not pages:
            return []

        total = len(pages)
        slides = []
        sec_no = 1
        for i, page in enumerate(pages):
            slides.append(_render_page(layout, page, i + 1, total, brand, label,
                                       footer, sec_no, stats))
            sec_no += len([b for b in page
                           if b.get('title') and not b['title'].endswith('(계속)')])
        return slides
    except Exception as e:
        print(f'DEBUG: 카드뉴스 렌더 실패: {e}')
        return []


def make_caption(text: str, brand: str = BRAND) -> str:
    """앨범 캡션(첫 장에만 붙음) — 제목 + 장수."""
    try:
        title, _ = parse_message(text)
    except Exception:
        title = ''
    t = title or brand
    if len(t) > 300:
        t = t[:300] + '…'
    return f'🗂 <b>{t}</b>\n카드뉴스 · {brand}'
