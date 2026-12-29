"""Pre-publish privacy scanner to prevent leaking personal secrets or screenshots to GitHub."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class PrivacyFinding:
    severity: str  # "error" | "warning"
    path: str
    message: str


FORBIDDEN_TRACKED_NAMES = {
    ".env",
    "config.local.yaml",
    "config.yaml",
    "cookies.json",
    "tokens.json",
}

FORBIDDEN_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".log", ".key", ".secret"}

SECRET_REGEXES: list[tuple[str, re.Pattern[str]]] = [
    ("Possible Cookie/Token secret", re.compile(r"(?i)(pt_key|wps_sid|authorization)\s*[:=]\s*['\"]?[A-Za-z0-9._\-%;=/+]{16,}")),
    ("Possible OpenAI/GitHub/Google API key", re.compile(r"\b(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})\b")),
    ("Possible Bark/Telegram webhook token", re.compile(r"(bark://api\.day\.app/[A-Za-z0-9]{12,}|tgram://\d{6,}:[A-Za-z0-9_\-]{20,})")),
]

REQUIRED_GITIGNORE_RULES = [
    ".env",
    "config.local.yaml",
    "*.png",
    "debug/",
    "upstream/repos/",
]


def _git_candidate_files(root: Path) -> list[Path]:
    """List tracked, staged, and unignored untracked files so leaks are caught before git add."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        seen: set[str] = set()
        result: list[Path] = []
        for line in proc.stdout.splitlines():
            clean = line.strip()
            if clean and clean not in seen:
                seen.add(clean)
                result.append(root / clean)
        return result
    except Exception:
        files: list[Path] = []
        for p in root.rglob("*"):
            if p.is_file() and ".git" not in p.parts and ".venv" not in p.parts:
                files.append(p)
        return files


def scan_privacy(root: Path) -> list[PrivacyFinding]:
    """Audit repository gitignore & candidate files for accidental secret/screenshot leaks."""
    findings: list[PrivacyFinding] = []
    gitignore_path = root / ".gitignore"
    if not gitignore_path.exists():
        findings.append(PrivacyFinding("error", ".gitignore", "缺少 .gitignore，存在泄露本地凭证风险！"))
    else:
        gi_text = gitignore_path.read_text(encoding="utf-8", errors="ignore")
        for rule in REQUIRED_GITIGNORE_RULES:
            if rule not in gi_text:
                findings.append(
                    PrivacyFinding("warning", ".gitignore", f"建议在 .gitignore 中加入保护规则: {rule}")
                )

    for path in _git_candidate_files(root):
        if not path.exists() or not path.is_file():
            continue
        rel = str(path.relative_to(root))
        if path.name in FORBIDDEN_TRACKED_NAMES:
            findings.append(
                PrivacyFinding("error", rel, "敏感个人配置文件不应被 Git 跟踪，请立即 `git rm --cached` 移除！")
            )
            continue
        if path.suffix.lower() in FORBIDDEN_EXTENSIONS:
            findings.append(
                PrivacyFinding("error", rel, "截图/日志/密钥文件不应提交到仓库，防止泄露手机隐私！")
            )
            continue
        if path.name.endswith(".example") or path.name.endswith(".example.yaml") or "tests/" in rel:
            continue

        # Only scan reasonably sized text files
        if path.stat().st_size > 1_000_000:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for label, regex in SECRET_REGEXES:
            if regex.search(content):
                findings.append(
                    PrivacyFinding("error", rel, f"检测到疑似明文凭证（{label}），请移至 .env！")
                )

    return findings
