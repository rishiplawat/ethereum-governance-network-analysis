from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Optional, Tuple


NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
WHITESPACE_RE = re.compile(r"\s+")
PID_RE = re.compile(r"^usr_[A-Za-z2-7]{16}$")
MOJIBAKE_MARKERS = ("\u00c3", "\u00c5", "\u00c2", "\u00e2", "\u00e5", "\u00e4")

# Characters that are not always normalized to ASCII cleanly via NFKD.
CHAR_REPLACEMENTS = {
    "\u0142": "l",
    "\u0141": "L",
    "\u0111": "d",
    "\u0110": "D",
    "\u00f0": "d",
    "\u00d0": "D",
    "\u00fe": "th",
    "\u00de": "Th",
    "\u00e6": "ae",
    "\u00c6": "AE",
    "\u0153": "oe",
    "\u0152": "OE",
    # Common mojibake forms observed in CSV / terminal output.
    "\u00c5\u201a": "l",
    "\u00e5\u201a": "l",
    "\u00c5\u0081": "L",
    "\u00e5\u0081": "L",
    "\u00c3\u00b0": "d",
    "\u00e3\u00b0": "d",
    "\u00c3\u0090": "D",
    "\u00e3\u0090": "D",
    "\u00c3\u00be": "th",
    "\u00e3\u00be": "th",
    "\u00c3\u009e": "Th",
    "\u00e3\u009e": "Th",
    "\u00c3\u00a6": "ae",
    "\u00e3\u00a6": "ae",
    "\u00c3\u2020": "AE",
    "\u00e3\u2020": "AE",
    "\u00c5\u201c": "oe",
    "\u00e5\u201c": "oe",
    "\u00c5\u2019": "OE",
    "\u00e5\u2019": "OE",
}


def _repair_mojibake(value: str) -> str:
    """Best-effort fix for UTF-8 text incorrectly decoded as latin-1/cp1252."""
    try:
        repaired = value.encode("latin1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value

    before = sum(value.count(marker) for marker in MOJIBAKE_MARKERS)
    after = sum(repaired.count(marker) for marker in MOJIBAKE_MARKERS)
    return repaired if after < before else value


def _strip_accents(value: str) -> str:
    value = _repair_mojibake(value)
    for source, target in CHAR_REPLACEMENTS.items():
        value = value.replace(source, target)
    normalized = unicodedata.normalize("NFKD", value)
    return normalized.encode("ascii", "ignore").decode("ascii")


def canonicalize_person_name(value: Optional[str]) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = _strip_accents(raw).lower()
    raw = NON_ALNUM_RE.sub(" ", raw)
    raw = WHITESPACE_RE.sub(" ", raw).strip()
    return raw


def compact_name_key(value: Optional[str]) -> str:
    canonical = canonicalize_person_name(value)
    return canonical.replace(" ", "")


def tokenize_name(value: Optional[str]) -> set[str]:
    canonical = canonicalize_person_name(value)
    if not canonical:
        return set()
    return {token for token in canonical.split(" ") if token}


def sequence_similarity(left: Optional[str], right: Optional[str]) -> float:
    left_norm = canonicalize_person_name(left)
    right_norm = canonicalize_person_name(right)
    if not left_norm or not right_norm:
        return 0.0
    return float(SequenceMatcher(None, left_norm, right_norm).ratio())


def token_jaccard(left_tokens: set[str], right_tokens: set[str]) -> float:
    if not left_tokens or not right_tokens:
        return 0.0
    union = left_tokens | right_tokens
    if not union:
        return 0.0
    return float(len(left_tokens & right_tokens) / len(union))


def surname_and_initial(value: Optional[str]) -> Tuple[str, str]:
    tokens = [token for token in canonicalize_person_name(value).split(" ") if token]
    if not tokens:
        return "", ""
    surname = tokens[-1]
    first_initial = tokens[0][0] if tokens[0] else ""
    return surname, first_initial


def surname_initial_match(left: Optional[str], right: Optional[str]) -> float:
    left_surname, left_initial = surname_and_initial(left)
    right_surname, right_initial = surname_and_initial(right)
    if not left_surname or not right_surname:
        return 0.0
    if left_surname != right_surname:
        return 0.0
    if not left_initial or not right_initial:
        return 0.0
    return 1.0 if left_initial == right_initial else 0.0


def compute_match_score(features: dict) -> float:
    if features.get("alias_exact"):
        return 1.0
    if features.get("exact_norm"):
        return 0.99
    if features.get("compact_exact"):
        return 0.96

    seq_sim = float(features.get("seq_similarity", 0.0))
    jac = float(features.get("token_jaccard", 0.0))
    init_surname = float(features.get("initial_surname_match", 0.0))
    overlap_ratio = float(features.get("proposal_overlap_ratio", 0.0))
    overlap_count = int(features.get("proposal_overlap_count", 0))

    score = (0.55 * seq_sim) + (0.20 * jac) + (0.15 * init_surname) + (0.10 * overlap_ratio)
    if overlap_count > 0:
        score += 0.05
    if seq_sim < 0.35 and overlap_count == 0:
        score *= 0.6
    if score < 0.0:
        return 0.0
    return float(min(score, 0.99))


def make_author_key(author_name: Optional[str]) -> str:
    return f"author:{canonicalize_person_name(author_name)}"


def normalize_pid(value: Optional[str]) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if text.lower().startswith("usr_"):
        token = text[4:]
        if re.fullmatch(r"[A-Za-z2-7]{16}", token):
            return f"usr_{token.upper()}"
    return ""


def make_author_pid_key(pid: str) -> str:
    normalized = normalize_pid(pid)
    return f"author_pid:{normalized}" if normalized else ""


def make_user_pid_key(pid: str) -> str:
    normalized = normalize_pid(pid)
    return f"user_pid:{normalized}" if normalized else ""


def make_user_key(platform: str, user_platform_id: str) -> str:
    return f"user:{str(platform).strip().lower()}:{str(user_platform_id).strip()}"


def parse_user_key(user_key: str) -> Optional[tuple[str, str]]:
    if not user_key or not user_key.startswith("user:"):
        return None
    parts = user_key.split(":", 2)
    if len(parts) != 3:
        return None
    platform = parts[1].strip().lower()
    user_platform_id = parts[2].strip()
    if not platform or not user_platform_id:
        return None
    return platform, user_platform_id


def parse_user_pid_key(user_key: str) -> Optional[str]:
    if not user_key or not str(user_key).startswith("user_pid:"):
        return None
    pid = str(user_key).split(":", 1)[1]
    normalized = normalize_pid(pid)
    if not normalized:
        return None
    return normalized
