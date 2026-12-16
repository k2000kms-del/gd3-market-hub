"""GD3 Market Hub - 텔레그램 카드뉴스 렌더러 (Pillow 전용)

완성된 브리핑 본문 텍스트를 받아 정사각형(1080x1080) 카드 슬라이드 세트로 변환한다.
- Pillow 미설치/렌더 실패 시 빈 리스트를 반환하며, 호출측은 텍스트만 발송한다(예외 전파 없음).
- 본문에 없는 수치를 만들어 넣지 않는다. 텍스트에 있는 문장만 카드로 옮긴다.
"""

import io
import os
import re

# ── 브랜드 설정 (색/문구만 바꾸면 전체 카드에 반영) ──
BRAND = "GD3 MARKET HUB"
FOOTER = "출처: GD3 Market Hub · 정보 제공용 · 투자 권유 아님"

W, H = 1080, 1080

COLOR_BG = (11, 18, 32)
COLOR_CARD = (255, 255, 255)
COLOR_NAVY = (23, 37, 63)
COLOR_GOLD = (255, 209, 61)
COLOR_GOLD_TEXT = (146, 101, 8)
COLOR_TEXT = (33, 41, 56)
COLOR_SUB = (116, 128, 146)
COLOR_LINE = (231, 236, 244)
COLOR_WATERMARK = (240, 244, 250)

BODY_W = 850
BODY_LH = 34
BODY_TOP_LIMIT = 972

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
    '\U000025A0-\U000025FF'
    '\U00002900-\U0000297F'
    '\U00002B00-\U00002BFF'
    '\U00002190-\U000021FF'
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


# ── 레이아웃(실제 렌더 높이 기준 페이지 분할) ──
_STAT_VALUE_RE = re.compile(r'^-?\d[\d,]*(?:\.\d+)?(?:%|p|원|달러|엔|억|조)?$')
_STAT_CHG_RE = re.compile(r'^[▲▼]?[+\-]?\d{1,4}(?:\.\d+)?[%p]?$')
_STAT_UNIT_RE = re.compile(r'(?:%|p|원|달러|엔|억|조)$')


def _extract_stats(sections, limit: int = 3):
    """'실측' 섹션에서 라벨/값/등락을 뽑아 상단 수치 박스로 승격한다(본문 수치 그대로)."""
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
            label = ' '.join(parts[:pick]).strip()
            if not label or len(label) > 14:
                continue
            chg = ''.join(parts[pick + 1:]) if len(parts) > pick + 1 else ''
            if chg and not _STAT_CHG_RE.match(chg):
                chg = ''
            out.append({'label': label, 'value': parts[pick], 'chg': chg, 'si': si, 'li': li})
            if len(out) >= limit:
                break
        return out
    return []


def _draw_stats(d, y, stats, fonts):
    if not stats:
        return 0
    gap = 12
    x0, x1 = 68, W - 68
    n = len(stats)
    bw = (x1 - x0 - gap * (n - 1)) / n
    f_lab, f_val, f_chg = fonts
    for i, st in enumerate(stats):
        bx = x0 + i * (bw + gap)
        d.rounded_rectangle([bx, y, bx + bw, y + 96], radius=16, fill=(246, 249, 253),
                            outline=COLOR_LINE, width=1)
        d.text((bx + 16, y + 14), st['label'], font=f_lab, fill=COLOR_SUB)
        d.text((bx + 16, y + 34), st['value'], font=f_val, fill=COLOR_NAVY)
        chg = st.get('chg') or ''
        if chg:
            up = ('▲' in chg) or chg.startswith('+')
            col = (214, 69, 69) if up else (32, 110, 200)
            d.text((bx + 16, y + 66), chg, font=f_chg, fill=col)
    return 118


def _headline_box_h(meas, headline, date_label):
    f_head = _font(40, bold=True)
    n = len(_wrap(meas, headline or BRAND, f_head, 860)[:3])
    return 24 + (30 if date_label else 0) + n * 52 + 18


def _make_blocks(meas, sections):
    """섹션 → 렌더 블록(줄바꿈 결과까지 미리 확정)."""
    f_body = _font(22, bold=False)
    blocks = []
    for sec in sections:
        title = sec.get('title') or ''
        rows = [_wrap(meas, ln, f_body, BODY_W) for ln in (sec.get('lines') or [])]
        rows = [r for r in rows if r and r[0]]
        h = (48 if title else 0) + sum(len(r) for r in rows) * BODY_LH + 28
        blocks.append({'title': title, 'rows': rows, 'h': h})
    return blocks


def _split_block(block, cap):
    """블록이 한 페이지를 넘으면 줄 단위로 쪼갠다(내용 유실 방지)."""
    title = block.get('title') or ''
    rows = block.get('rows') or []
    chunks, cur, used = [], [], (48 if title else 0)
    for row in rows:
        rh = len(row) * BODY_LH
        if cur and used + rh + 28 > cap:
            chunks.append((title, cur, used + 28))
            title = (title + ' (계속)') if title else ''
            cur, used = [], (48 if title else 0)
        cur.append(row)
        used += rh
    if cur:
        chunks.append((title, cur, used + 28))
    return [{'title': t, 'rows': r, 'h': h} for t, r, h in chunks]


def _paginate(blocks, cap):
    pages, cur, used = [], [], 0
    for block in blocks:
        chunks = _split_block(block, cap) if block['h'] > cap else [block]
        for c in chunks:
            if cur and used + c['h'] > cap:
                pages.append(cur)
                cur, used = [], 0
            cur.append(c)
            used += c['h']
    if cur:
        pages.append(cur)
    return pages or [[]]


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
                        fill=(COLOR_WATERMARK[0], COLOR_WATERMARK[1], COLOR_WATERMARK[2], 70))
        layer = layer.rotate(24, resample=Image.BICUBIC, expand=False)
        crop = layer.crop(((S - W) // 2, (S - H) // 2, (S + W) // 2, (S + H) // 2))
        im.paste(crop, (0, 0), crop)
    except Exception:
        pass


def _render_page(blocks, page_no, total, brand, date_label, headline, footer,
                 start_no, top_y, stats=None):
    from PIL import Image, ImageDraw
    im = Image.new('RGB', (W, H), COLOR_BG)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([34, 34, W - 34, H - 34], radius=32, fill=COLOR_CARD)
    _paste_watermark(im)

    f_brand = _font(21, bold=True)
    f_badge = _font(19, bold=True)
    f_date = _font(20, bold=True)
    f_head = _font(40, bold=True)
    f_sec = _font(25, bold=True)
    f_sec_c = _font(21, bold=True)
    f_num = _font(18, bold=True)
    f_body = _font(22, bold=False)
    f_foot = _font(15, bold=False)

    # 상단 브랜드 + 슬라이드 번호
    y = 64
    d.text((68, y), brand, font=f_brand, fill=COLOR_NAVY)
    badge = f'{page_no}/{total}'
    bw = d.textlength(badge, font=f_badge) + 30
    d.rounded_rectangle([W - 68 - bw, y - 3, W - 68, y + 29], radius=16, fill=COLOR_NAVY)
    d.text((W - 68 - bw + 15, y + 1), badge, font=f_badge, fill=(255, 255, 255))

    # 헤드라인 (노란 스티커 박스)
    box_y0 = 112
    head_lines = _wrap(d, headline or brand, f_head, 860)[:3]
    box_h = 24 + (30 if date_label else 0) + len(head_lines) * 52 + 18
    d.rounded_rectangle([64, box_y0, W - 64, box_y0 + box_h], radius=22, fill=COLOR_GOLD)
    ty = box_y0 + 16
    if date_label:
        d.text((88, ty), date_label, font=f_date, fill=COLOR_GOLD_TEXT)
        ty += 30
    for ln in head_lines:
        d.text((88, ty), ln, font=f_head, fill=COLOR_NAVY)
        ty += 52

    y = box_y0 + box_h + 18
    if stats:
        y += _draw_stats(d, y, stats, (_font(15, bold=False), _font(23, bold=True), _font(15, bold=True)))
        y += 16

    y = top_y
    drawn = 0
    for block in blocks:
        title = block.get('title') or ''
        rows = block.get('rows') or []
        is_cont = title.endswith('(계속)')
        if title:
            if is_cont:
                d.text((78, y + 6), title, font=f_sec_c, fill=COLOR_SUB)
            else:
                d.rounded_rectangle([68, y, 108, y + 38], radius=11, fill=COLOR_NAVY)
                num = str(start_no + drawn)
                drawn += 1
                nw = d.textlength(num, font=f_num)
                d.text((88 - nw / 2, y + 8), num, font=f_num, fill=(255, 255, 255))
                d.text((122, y + 5), title, font=f_sec, fill=COLOR_NAVY)
            y += 48
        for row in rows:
            for k, part in enumerate(row):
                if k == 0:
                    d.ellipse([80, y + 13, 88, y + 21], fill=COLOR_SUB)
                d.text((104, y), part, font=f_body, fill=COLOR_TEXT)
                y += BODY_LH
        y += 12
        d.line([68, y, W - 68, y], fill=COLOR_LINE, width=1)
        y += 16

    d.line([68, H - 92, W - 68, H - 92], fill=COLOR_LINE, width=1)
    d.text((68, H - 74), footer, font=f_foot, fill=COLOR_SUB)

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
        meas_img = Image.new('RGB', (10, 10))
        meas = ImageDraw.Draw(meas_img)

        label = date_label if date_label is not None else _guess_date(text)
        head = title or brand
        if label and label in head:
            head = head.replace(label, '').strip(' ·-()[]')
        head = head or title or brand

        top_y = 112 + _headline_box_h(meas, head, label) + 34
        stats = _extract_stats(sections)
        if stats:
            drop = {(s['si'], s['li']) for s in stats}
            kept = []
            for si, sec in enumerate(sections):
                lines = [l for li, l in enumerate(sec.get('lines') or []) if (si, li) not in drop]
                if lines:
                    kept.append({'title': sec.get('title') or '', 'lines': lines})
            sections = kept
            top_y += 118 + 16
        cap = BODY_TOP_LIMIT - top_y
        pages = _paginate(_make_blocks(meas, sections), cap)
        pages = [p for p in pages if p][:max_slides]
        if not pages:
            return []

        total = len(pages)
        slides = []
        sec_no = 1
        for i, page in enumerate(pages):
            slides.append(_render_page(page, i + 1, total, brand, label, head,
                                       footer, sec_no, top_y, stats))
            sec_no += len([b for b in page if b.get('title') and not b['title'].endswith('(계속)')])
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
