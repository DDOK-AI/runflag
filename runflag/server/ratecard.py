"""Public standard token prices in USD per million, checked 2026-12-12.

Used only when there is no effective workspace override. No external requests.
Cache retention defaults are 5 minutes for Claude, 30 minutes for GPT.
"""

from decimal import Decimal

CLAUDE = "https://platform.claude.com/docs/en/about-claude/pricing"
OPENAI = "https://developers.openai.com/api/docs/models/"
GEMINI = "https://ai.google.dev/gemini-api/docs/pricing#gemini-4-neon"
PARTS = ("input", "output", "cache_read", "cache_write")
# (base, input length above which the whole request is repriced, long, source, terms)
BOOK = {
    "claude-opus-5-5": ((4, 20, 0.20, 5), 0, None, CLAUDE, "캐시 쓰기 5분"),
    "claude-sonnet-5-5": ((2, 10, 0.10, 2.50), 0, None, CLAUDE, "캐시 쓰기 5분"),
    "claude-haiku-5-5": (
        (0.10, 0.50, 0.01, 0.125),
        100_000,
        (0.50, 2.50, 0.05, 0.625),
        CLAUDE,
        "캐시 쓰기 5분",
    ),
    "gemini-4-neon": (
        (3, 15, 0.15, 3),
        0,
        None,
        GEMINI,
        "자동 캐싱 전용 · 쓰기는 일반 입력으로 간주",
    ),
    **{
        name: (
            (8, 40, 0.40, 10),
            272_000,
            (16, 60, 0.80, 20),
            OPENAI + name,
            "캐시 쓰기 30분",
        )
        for name in ("gpt-6.2-astra", "gpt-6.3-astra")
    },
}


def presets():
    for_ui = []
    for name, (base, cap, long, url, note) in BOOK.items():
        if long:
            note += (
                f" · 입력 {cap:,} 초과 시 전체 요청 단가 "
                + " / ".join(map(str, long))
                + " (입력·출력·읽기·쓰기)"
            )
        for_ui.append(
            dict(zip(PARTS, base)) | {"model": name, "link": url, "note": note}
        )
    return for_ui


def _micros(values):
    return {
        part: int(Decimal(str(value)) * 1_000_000) for part, value in zip(PARTS, values)
    }


_RATES = {
    name: (_micros(base), cap, _micros(long) if long else None)
    for name, (base, cap, long, _, _) in BOOK.items()
}


def default_price(model, inp):
    if model not in _RATES:
        return None
    normal, cap, extended = _RATES[model]
    return extended if extended and inp > cap else normal
