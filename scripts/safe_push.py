#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GD3 안전 푸시 도구 — 토큰을 채팅/명령줄/로그에 노출하지 않고 GitHub에 반영한다.

원칙
- 토큰은 이 프로세스 내부에서만 읽고, stdout/stderr/인자 어디에도 출력하지 않는다.
- 푸시 전에 대상 파일에서 비밀값 패턴(토큰/키)과 비밀 파일명을 검사해 차단한다.

토큰 조회 순서 (값은 절대 출력하지 않음)
1. 환경변수 GH_TOKEN / GITHUB_TOKEN
2. 프로젝트 .streamlit/secrets.toml (또는 streamlit_app/.streamlit/secrets.toml) 의 GITHUB_TOKEN / GH_PAT
3. ~/.config/gd3/gh_token 파일

사용 예
  python scripts/safe_push.py --check
  python scripts/safe_push.py --files desk_cards.py streamlit_app/desk_cards.py -m "메시지"
  python scripts/safe_push.py --files AGENTS.md --delete old_file.py -m "메시지"
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = "k2000kms-del/gd3-market-hub"
TOKEN_KEYS = ("GITHUB_TOKEN", "GH_PAT")

# 푸시 전 비밀값 스캔 (파일 내용)
SECRET_PATTERNS = [
    ("github_pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("github_token", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z\-_]{30,}")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("api_secret_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
]
SECRET_FILE_NAMES = {"secrets.toml", ".env", ".netrc", ".npmrc", ".pypirc"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")


def _redact(text: str, token: str = "") -> str:
    s = str(text)
    if token:
        s = s.replace(token, "***")
    for _label, pat in SECRET_PATTERNS:
        s = pat.sub("***", s)
    return s


def _parse_secret_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    for m in re.finditer(r'^\s*([A-Za-z0-9_]+)\s*=\s*["\']([^"\']+)["\']', text, re.M):
        if m.group(1) in TOKEN_KEYS and m.group(2).strip():
            return m.group(2).strip()
    return ""


def load_token():
    """(토큰, 출처설명) 반환. 출처에는 값이 포함되지 않는다."""
    for env_name in ("GH_TOKEN", "GITHUB_TOKEN"):
        v = (os.environ.get(env_name) or "").strip()
        if v:
            return v, f"환경변수 {env_name}"
    for rel in (".streamlit/secrets.toml", "streamlit_app/.streamlit/secrets.toml"):
        p = ROOT / rel
        if p.exists():
            v = _parse_secret_file(p)
            if v:
                return v, rel
    p = Path.home() / ".config" / "gd3" / "gh_token"
    if p.exists():
        try:
            v = p.read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            v = ""
        if v:
            return v, str(p)
    return "", ""


def _request(method: str, url: str, token: str, payload=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "gd3-safe-push",
    }
    if token:
        headers["Authorization"] = f"token {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            body = r.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", "ignore")[:260]
        except Exception:
            body = ""
        raise RuntimeError(_redact(f"GitHub API {e.code}: {body}", token)) from None
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(_redact(f"요청 실패: {e}", token)) from None


def scan_files(paths):
    """푸시 대상 파일의 비밀값/비밀파일 여부를 검사한다(값은 출력하지 않음)."""
    problems = []
    root = ROOT.resolve()
    for rel in paths:
        p = (ROOT / rel).resolve()
        try:
            rel_posix = p.relative_to(root).as_posix()
        except ValueError:
            problems.append((rel, "프로젝트 밖 경로"))
            continue
        if not p.is_file():
            problems.append((rel, "파일 없음"))
            continue
        name = p.name.lower()
        if (name in SECRET_FILE_NAMES or name.startswith(".env.")
                or name.endswith(SECRET_SUFFIXES)
                or rel_posix.endswith(".streamlit/secrets.toml")):
            problems.append((rel, "비밀 파일 이름"))
            continue
        text = p.read_bytes().decode("utf-8", "ignore")
        for label, pat in SECRET_PATTERNS:
            if pat.search(text):
                problems.append((rel, f"비밀값 패턴({label})"))
    return problems


def push_files(token: str, repo: str, branch: str, files, message: str,
               delete=()) -> str:
    api = f"https://api.github.com/repos/{repo}"
    last_err = None
    for attempt in range(1, 4):
        try:
            head = _request("GET", f"{api}/git/ref/heads/{branch}", token)["object"]["sha"]
            base_tree = _request("GET", f"{api}/git/commits/{head}", token)["tree"]["sha"]
            entries = []
            for rel in files:
                p = (ROOT / rel).resolve()
                content = base64.b64encode(p.read_bytes()).decode("ascii")
                blob = _request("POST", f"{api}/git/blobs", token,
                                {"content": content, "encoding": "base64"})
                entries.append({"path": rel.replace("\\", "/"), "mode": "100644",
                                "type": "blob", "sha": blob["sha"]})
                print(f"  준비 ok: {rel}")
            for rel in delete:
                entries.append({"path": rel.replace("\\", "/"), "mode": "100644",
                                "type": "blob", "sha": None})
                print(f"  삭제 예정: {rel}")
            if not entries:
                raise RuntimeError("반영할 파일이 없습니다")
            tree = _request("POST", f"{api}/git/trees", token,
                            {"base_tree": base_tree, "tree": entries})
            commit = _request("POST", f"{api}/git/commits", token,
                              {"message": message, "tree": tree["sha"], "parents": [head]})
            _request("PATCH", f"{api}/git/refs/heads/{branch}", token,
                     {"sha": commit["sha"], "force": False})
            return commit["sha"]
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"  시도 {attempt} 실패: {_redact(str(e), token)}", file=sys.stderr)
            if attempt < 3:
                time.sleep(4)
    raise RuntimeError(_redact(str(last_err), token))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="토큰을 노출하지 않는 GitHub 푸시 도구")
    ap.add_argument("--files", nargs="+", default=[], help="반영할 프로젝트 상대경로들")
    ap.add_argument("--delete", nargs="+", default=[], help="삭제할 프로젝트 상대경로들")
    ap.add_argument("-m", "--message", default="", help="커밋 메시지")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--branch", default="main")
    ap.add_argument("--check", action="store_true", help="토큰/권한 확인만 수행")
    args = ap.parse_args(argv)

    token, source = load_token()
    if not token:
        print("토큰을 찾지 못했습니다. .streamlit/secrets.toml 의 GITHUB_TOKEN 또는 "
              "환경변수 GH_TOKEN 을 설정하세요.")
        return 2
    print(f"토큰 소스: {source} (값은 출력하지 않음)")

    if args.check:
        try:
            repo_info = _request("GET", f"https://api.github.com/repos/{args.repo}", token)
            perms = repo_info.get("permissions") or {}
            # 실제 쓰기 권한 확인: 빈 blob 생성 프로브 (실패하면 토큰 스코프 부족)
            write_ok = False
            try:
                probe = _request("POST", f"https://api.github.com/repos/{args.repo}/git/blobs",
                                 token, {"content": "", "encoding": "base64"})
                write_ok = bool(probe.get("sha"))
            except Exception as e:  # noqa: BLE001
                print(f"쓰기 프로브 실패: {_redact(str(e), token)}")
            print(f"저장소 접근 OK: {args.repo} | push 권한={bool(perms.get('push'))} "
                  f"| 쓰기 가능={write_ok} | private={bool(repo_info.get('private'))}")
            if not write_ok:
                print("→ 토큰에 쓰기 스코프가 없습니다. classic 토큰은 'repo' 스코프, "
                      "fine-grained 토큰은 Contents: Read and write 권한이 필요합니다.")
            return 0 if (perms.get("push") and write_ok) else 1
        except Exception as e:  # noqa: BLE001
            print(f"확인 실패: {_redact(str(e), token)}")
            return 1

    if not args.message:
        print("커밋 메시지(-m)가 필요합니다.")
        return 2

    problems = scan_files(args.files)
    if problems:
        print("비밀값/비밀파일 검사에서 차단되었습니다:")
        for rel, why in problems:
            print(f"  - {rel}: {why}")
        return 3

    try:
        sha = push_files(token, args.repo, args.branch, args.files, args.message, args.delete)
        print(f"PUSH OK: {sha}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"PUSH 실패: {_redact(str(e), token)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
