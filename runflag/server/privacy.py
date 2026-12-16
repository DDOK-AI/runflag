"""Minimize decoded OTLP attributes before any SQLite, index or evaluator write."""

import hmac
import json
import os
import re

MASK = "[가림]"
_SENSITIVE = re.compile(
    r"(?:^|[._:/-])(?:authorization|proxy[-_]?authorization|(?:set[-_]?)?cookie|password|passwd|"
    r"api[-_]?key|(?:client[-_]?|app[-_]?)?secret|private[-_]?key|"
    r"(?:(?:access|refresh|id|auth|session|security|bearer)[-_]?)?token|connection[-_]?string)$",
    re.IGNORECASE,
)
_INLINE = re.compile(
    r"""(?i)\b(?:bearer[ \t]+[\w.+/=-]+|(?:sk-|ghp_|gho_|github_pat_|glpat-|pypi-|sw_)[a-z0-9_-]{12,})"""
    r"""|(?:\b(?:api[_-]?key|(?:access[_-]?|refresh[_-]?|auth[_-]?)?token|password|passwd|"""
    r"""client[_-]?secret|secret|authorization|cookie)\b["']?[ \t]*[:=][ \t]*"""
    r"""(?:"[^"\n]*"|'[^'\n]*'|(?:bearer[ \t]+|basic[ \t]+)?[^\s,;&"']+))"""
)
_PRIVATE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
)
_URL = re.compile(r"(?i)([a-z][a-z0-9+.-]{0,20}://)[^/@\s]+@")
# Keep only protocol fields needed for linkage, timing, attribution and cost.
_FIELDS = frozenset(
    [
        "user.id",
        "user_id",
        "enduser.id",
        "session.id",
        "runflag.batch.id",
        "runflag.batch.item_id",
        "runflag.batch.size",
        "runflag.batch.attempt",
        "session_id",
        "service.name",
        "host.name",
        "gen_ai.agent.name",
        "gen_ai.workflow.name",
        "gen_ai.operation.name",
        "gen_ai.conversation.id",
        "gen_ai.provider.name",
        "gen_ai.system",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.tool.name",
        "llm.response.model_name",
        "llm.model_name",
        "llm.request.model_name",
        "embedding.model_name",
        "reranker.model_name",
        "tool.name",
        "error.type",
        "openinference.span.kind",
        "coding_agent.live",
        "coding_agent.provisional",
        "coding_agent.phase",
        "coding_agent.sequence",
        "coding_agent.parent_trace_id",
        "coding_agent.canonical_id",
        "coding_agent.timing.has_end",
        "langfuse.session.id",
        "langfuse.user.id",
        "langfuse.observation.type",
        "langfuse.observation.level",
        "langfuse.observation.model",
        "langfuse.observation.metadata.subagentSessionId",
        "langfuse.trace.metadata.agent",
        "langfuse.trace.metadata.hostname",
        "langfuse.trace.metadata.complete",
        "langfuse.trace.metadata.parentTraceId",
        "langfuse.trace.metadata.subagent",
        "langfuse.trace.metadata.subagentSessionId",
        "langfuse.trace.metadata.turnIndex",
        "vcs.repository.name",
        "vcs.ref.head.revision",
        "vcs.provider.name",
        "runflag.skill.name",
        "runflag.skill.version",
    ]
)
_NUMERIC = frozenset(
    [
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.prompt_tokens",
        "gen_ai.usage.completion_tokens",
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.cache_write.input_tokens",
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.usage.reasoning_tokens",
        "llm.token_count.prompt",
        "llm.token_count.completion",
        "llm.token_count.total",
        "llm.token_count.prompt_details.cache_read",
        "llm.token_count.prompt_details.cache_write",
    ]
)
_USAGE = "langfuse.observation.usage_details"


def mode():
    value = os.getenv("RUNFLAG_OTLP_MODE", "redact").strip().lower()
    if value not in ("redact", "metadata"):
        raise ValueError("RUNFLAG_OTLP_MODE 설정은 redact 또는 metadata여야 합니다.")
    return value


def mask(text):
    if not isinstance(text, str):
        return text
    if "-----BEGIN " in text:
        text = _PRIVATE.sub(MASK, text)
    if "://" in text and "@" in text:
        text = _URL.sub(r"\1" + MASK + "@", text)
    return _INLINE.sub(MASK, text)


def _clean(value, depth=0):
    if isinstance(value, str):
        if depth < 8 and value.lstrip().startswith(("{", "[")):
            try:
                obj = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                clean = _clean(obj, depth + 1)
                if clean == obj:
                    return value
                return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
        return mask(value)
    if isinstance(value, dict):
        return {
            mask(k): MASK if _SENSITIVE.search(k) else _clean(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value]
    return value


def _counts(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    if not isinstance(value, dict):
        return {}
    return {
        k: int(v)
        for k, v in value.items()
        if k
        in (
            "input",
            "output",
            "total",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "cache_read",
            "cache_write",
            "cache_creation",
            "reasoning",
            "input_cache_read",
            "input_cached_tokens",
            "input_cache_creation",
            "input_cache_write_tokens",
        )
        and re.fullmatch("[0-9]{1,18}", str(v))
    }


def attributes(fields, metadata):
    if not metadata:
        return _clean(fields)
    result = {}
    for name, value in fields.items():
        if name == _USAGE:
            result[name] = _counts(value)
        elif name in _NUMERIC and re.fullmatch("[0-9]{1,18}", str(value)):
            result[name] = int(value)
        elif name in _FIELDS and isinstance(value, (str, int, float, bool)):
            result[name] = mask(value)
    return result


def label(value, metadata, fallback):
    if not metadata:
        return mask(value)
    if fallback == "event" and value in (
        "agent_start",
        "agent_end",
        "session_shutdown",
        "exception",
    ):
        return value
    return fallback


# ---------------------------------------------------------------- Korean personal data
# Opt-in per data class (dataclass.py). Each rule validates its format, and a
# checksum where one exists, before masking. Counts per type are kept; the
# matched text never is.

KR_TYPES = {
    "rrn": "주민등록번호",
    "frn": "외국인등록번호",
    "phone": "전화번호",
    "account": "계좌번호",
    "brn": "사업자등록번호",
    "passport": "여권번호",
    "card": "카드번호",
    "email": "이메일",
    "address": "주소",
}
# Identity fields keep linkage: a detected value becomes a keyed pseudonym.
IDENTITY = frozenset(["user.id", "user_id", "enduser.id", "langfuse.user.id"])
# Only digit runs that can be personal numbers: 10-19 digits, or 2-6 digits
# followed by hyphenated groups. The first token is a plain digit so the regex
# engine can skip ahead quickly; the boundary check follows it.
_NUM = re.compile(
    r"[0-9](?<![0-9A-Za-z_.\-/+][0-9])(?:[0-9]{9,18}|[0-9]{1,5}(?:-[0-9]{1,7}){1,4})"
    r"(?![0-9A-Za-z_\-/]|\.[0-9])"
)
_INTL = re.compile(r"\+82[- ]?((?:[0-9]{1,2}(?:-[0-9]{3,4}){2})|[0-9]{9,10})(?![0-9A-Za-z_-])")
_SPACED_CARD = re.compile(r"[0-9](?<![0-9][0-9])[0-9]{3}(?: [0-9]{4}){3}(?![0-9])")
_EMAIL = re.compile(r"(?<![\w.+-])([A-Za-z0-9][A-Za-z0-9._%+-]{0,63})@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24})(?![\w-])")
_PASSPORT = re.compile(r"[MSRODG](?<![A-Za-z0-9][MSRODG])[0-9]{3}[A-Z][0-9]{4}(?![A-Za-z0-9])")
_PASSPORT_OLD = re.compile(r"(?i:여권|passport)[^0-9A-Za-z\n]{0,12}([MSROD]\d{8})(?![A-Za-z0-9])")
_ACCOUNT_WORDS = ("계좌", "입금", "송금", "은행", "뱅크", "account")
_ACCOUNT_CONTEXT = re.compile(r"(?:계좌|입금|송금|은행|뱅크|account)[^\d\n]{0,12}(\d{10,14})(?![\d-])", re.IGNORECASE)
_ROAD = re.compile(r"(?<=[시군구]\s)[가-힣0-9]{1,20}(?:로|길)\s?\d{1,5}(?:-\d{1,5})?(?:\s?,?\s?\d{1,4}동)?(?:\s?\d{1,5}호)?")
_LOT = re.compile(r"(?<=[시군구]\s)[가-힣0-9]{1,10}(?:동|읍|면|리|가)\s(?:산\s?)?\d{1,5}(?:-\d{1,5})?(?:번지)?")
_UNIT = re.compile(r"[0-9](?<![0-9][0-9])[0-9]{0,3}동\s?[0-9]{1,5}호")
_HINT = re.compile(r"[0-9@]")
_ACCOUNT_SHAPES = frozenset(
    [
        (6, 2, 6), (3, 2, 4, 3),  # KB국민
        (3, 3, 6), (3, 2, 6),  # 신한, SC제일
        (4, 3, 6),  # 우리
        (3, 6, 5),  # 하나
        (3, 4, 4, 2),  # NH농협
        (3, 6, 2, 3),  # IBK기업
        (4, 2, 7),  # 카카오뱅크
        (4, 4, 4),  # 토스뱅크
    ]
)
_PHONE_AREA = re.compile(r"0(?:2|3[1-3]|4[1-4]|5[1-5]|6[1-4]|70|50[2-8])")


def _date_ok(digits, century_digit):
    year = int(digits[:2]) + {"1": 1900, "2": 1900, "5": 1900, "6": 1900,
                              "3": 2000, "4": 2000, "7": 2000, "8": 2000}[century_digit]
    month, day = int(digits[2:4]), int(digits[4:6])
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return False
    if month == 2:
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        return day <= (29 if leap else 28)
    return day <= (30 if month in (4, 6, 9, 11) else 31)


def rrn_check(digits):
    """Checksum digit of the pre-2020-10 registration number (12 digits in)."""
    total = sum(int(d) * w for d, w in zip(digits[:12], (2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5)))
    return (11 - total % 11) % 10


def frn_check(digits):
    total = sum(int(d) * w for d, w in zip(digits[:12], (2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5)))
    return (13 - total % 11) % 10


def brn_check(digits):
    weights = (1, 3, 7, 1, 3, 7, 1, 3, 5)
    total = sum(int(d) * w for d, w in zip(digits[:9], weights)) + int(digits[8]) * 5 // 10
    return (10 - total % 10) % 10


def luhn(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _registration(digits, hyphen):
    if len(digits) != 13 or digits[6] not in "12345678" or not _date_ok(digits[:6], digits[6]):
        return None
    kind = "rrn" if digits[6] in "1234" else "frn"
    if hyphen:
        # Numbers issued since 2020-10 have no checksum. The hyphenated
        # format with a valid birth date and sex digit is masked as written.
        return kind
    check = rrn_check(digits) if kind == "rrn" else frn_check(digits)
    return kind if int(digits[12]) == check else None


def _card(digits):
    return 13 <= len(digits) <= 19 and digits[0] in "345692" and luhn(digits)


def _classify(intl, text):
    groups = text.split("-")
    shape = tuple(map(len, groups))
    digits = "".join(groups)
    if intl:
        local = "0" + digits.replace(" ", "")
        if local.startswith("01") and len(local) in (10, 11) or _PHONE_AREA.match(local) and 9 <= len(local) <= 11:
            return "phone"
        return None
    if shape == (6, 7):
        return _registration(digits, True)
    if shape == (13,):
        found = _registration(digits, False)
        if found:
            return found
    if len(groups) == 1:
        if len(digits) in (10, 11) and re.fullmatch(r"01[016789]\d{7,8}", digits):
            return "phone"
        if len(digits) in (15, 16) and _card(digits):
            return "card"
        return None
    if shape in ((3, 4, 4), (3, 3, 4)) and re.fullmatch(r"01[016789]", groups[0]):
        return "phone"
    if len(groups) == 3 and shape[1] in (3, 4) and shape[2] == 4 and _PHONE_AREA.fullmatch(groups[0]):
        return "phone"
    if shape == (3, 2, 5):
        return "brn" if int(digits[9]) == brn_check(digits) else None
    if shape in ((4, 4, 4, 4), (4, 6, 5), (4, 6, 4)):
        return "card" if _card(digits) else None
    if shape in _ACCOUNT_SHAPES:
        return "account"
    return None


def _tag(kind):
    return f"[가림:{KR_TYPES[kind]}]"


def kr_mask(text, counts):
    """Mask Korean personal data in text and add per-type counts."""
    if not isinstance(text, str) or not _HINT.search(text):
        return text

    def hit(kind):
        counts[kind] = counts.get(kind, 0) + 1
        return _tag(kind)

    if "@" in text:
        text = _EMAIL.sub(lambda m: m.group(0) if m.group(1).lower() == "git" else hit("email"), text)
    text = _SPACED_CARD.sub(
        lambda m: hit("card") if _card(m.group(0).replace(" ", "")) else m.group(0), text
    )

    if "+82" in text:
        text = _INTL.sub(lambda m: hit("phone") if _classify(True, m.group(1)) else m.group(0), text)

    def number(m):
        kind = _classify(False, m.group(0))
        return hit(kind) if kind else m.group(0)

    text = _NUM.sub(number, text)
    if not _HINT.search(text):
        return text
    lower = text.lower()
    if any(word in lower for word in _ACCOUNT_WORDS):
        text = _ACCOUNT_CONTEXT.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + hit("account"), text)
    text = _PASSPORT.sub(lambda m: hit("passport"), text)
    if "여권" in text or "passport" in lower:
        text = _PASSPORT_OLD.sub(lambda m: m.group(0)[: m.start(1) - m.start(0)] + hit("passport"), text)
    if "로" in text or "길" in text:
        text = _ROAD.sub(lambda m: hit("address"), text)
    if any(ch in text for ch in "동읍면리가"):
        text = _LOT.sub(lambda m: hit("address"), text)
    if "호" in text and "동" in text:
        text = _UNIT.sub(lambda m: hit("address"), text)
    return text


class Redactor:
    """One span's minimization: the server mode, optional Korean rules and counts."""

    def __init__(self, metadata=False, kr=False, salt=""):
        self.metadata = metadata
        self.kr = kr
        self.salt = salt
        self.counts = {}

    def mask(self, text):
        text = mask(text)
        return kr_mask(text, self.counts) if self.kr else text

    def _identity(self, value):
        if not self.kr or not isinstance(value, str):
            return mask(value)
        found = {}
        cleaned = kr_mask(mask(value), found)
        if not found:
            return cleaned
        for kind, n in found.items():
            self.counts[kind] = self.counts.get(kind, 0) + n
        digest = hmac.new(self.salt.encode(), value.encode(), "sha256").hexdigest()[:16]
        return "가명-" + digest

    def _clean(self, value, depth=0, key=None):
        if isinstance(value, str):
            if key in IDENTITY:
                return self._identity(value)
            if depth < 8 and value.lstrip().startswith(("{", "[")):
                try:
                    obj = json.loads(value)
                except (ValueError, RecursionError):
                    pass
                else:
                    clean = self._clean(obj, depth + 1)
                    if clean == obj:
                        return value
                    return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
            return self.mask(value)
        if isinstance(value, dict):
            return {
                self.mask(k): MASK if _SENSITIVE.search(k) else self._clean(v, depth + 1, k)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self._clean(v, depth + 1) for v in value]
        return value

    def attributes(self, fields):
        if not self.kr:
            return attributes(fields, self.metadata)
        if not self.metadata:
            return self._clean(fields)
        result = attributes(fields, True)
        for name, value in result.items():
            if isinstance(value, str):
                result[name] = self._identity(value) if name in IDENTITY else kr_mask(value, self.counts)
        return result

    def label(self, value, fallback):
        result = label(value, self.metadata, fallback)
        if self.kr and not self.metadata:
            return kr_mask(result, self.counts)
        return result

    def content(self, value):
        """Re-clean already stored text or structures, e.g. on a stricter class."""
        return self._clean(value) if self.kr else value
