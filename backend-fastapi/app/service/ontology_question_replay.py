"""닫힌 예시 저장 경고와 로직 검증 결과 기록(AGENT-517).

경고는 저장을 막지 않는다. 날짜 찾기는 흔한 표기만 알아보므로 오탐이 날 수 있고,
문구에 그렇게 적는다.
"""

import re
from datetime import date, datetime, timedelta

from app.service.ontology_question_replay_models import period_start

NOW_FUNCTIONS = re.compile(
    r"\b(?:(?:SYSDATE|SYSTIMESTAMP|CURRENT_DATE|CURRENT_TIMESTAMP|LOCALTIMESTAMP)\b|"
    r"(?:NOW|GETDATE|CURDATE)\s*\()",
    re.I,
)
# 주석과 문자열을 앞에서부터 함께 읽어야 주석 안 따옴표, 문자열 안 --를 바르게 가른다.
_TOKENS = re.compile(r"--[^\n]*|/\*.*?\*/|'((?:[^']|'')*)'", re.S)
_FORMATS = {
    "YYYY-MM-DD": "%Y-%m-%d",
    "YYYYMMDD": "%Y%m%d",
    "YYYY/MM/DD": "%Y/%m/%d",
    "YYYY.MM.DD": "%Y.%m.%d",
}
_TIME_FORMATS = {" HH24:MI:SS": " %H:%M:%S", "HH24MISS": "%H%M%S"}
_TO_DATE = re.compile(r"\bTO_(?:DATE|TIMESTAMP)\s*\(\s*'([^']*)'\s*,\s*'([^']*)'", re.I)
_LITERAL_FORMS = (
    (re.compile(r"\d{4}-\d{2}-\d{2}"), "%Y-%m-%d"),
    (re.compile(r"\d{4}/\d{2}/\d{2}"), "%Y/%m/%d"),
    (re.compile(r"\d{4}\.\d{2}\.\d{2}"), "%Y.%m.%d"),
    (re.compile(r"\d{8}"), "%Y%m%d"),
    (re.compile(r"\d{14}"), "%Y%m%d%H%M%S"),
)


def _parse(text, pattern):
    try:
        value = datetime.strptime(text, pattern)
    except ValueError:
        return None
    return value if 1900 <= value.year <= 2199 else None


def _literal(text):
    """따옴표 안 날짜 문자열 하나. 날짜 뒤 시각(' HH:MM[:SS[.f]]' 또는 'T…')을 허용한다."""
    text = text.strip()
    head, _, rest = text.replace("T", " ", 1).partition(" ")
    for pattern, fmt in _LITERAL_FORMS:
        if pattern.fullmatch(head):
            value = _parse(head, fmt)
            if value is None:
                return None
            if not rest:
                return value
            match = re.fullmatch(r"(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?", rest)
            if not match or len(head) == 14:
                return None
            try:
                return value.replace(
                    hour=int(match[1]), minute=int(match[2]), second=int(match[3] or 0)
                )
            except ValueError:
                return None
    return None


def _code(sql):
    """주석을 지우고 문자열을 빈 따옴표로 바꾼 SQL과, 문자열 값 목록."""
    strings = []

    def keep(match):
        if match.group(1) is None:
            return " "
        strings.append(match.group(1).replace("''", "'"))
        return "''"

    return _TOKENS.sub(keep, sql), strings


def sql_dates(sql):
    """SQL에 보이는 날짜·시각 후보. 주석을 빼고 따옴표 안 값만 본다."""
    _, strings = _code(sql)
    sql = _TOKENS.sub(lambda m: " " if m.group(1) is None else m.group(0), sql)
    found = []
    for match in _TO_DATE.finditer(sql):
        value, fmt = match[1], match[2].upper()
        pattern = None
        for name, date_fmt in _FORMATS.items():
            if fmt == name:
                pattern = date_fmt
            for time_name, time_fmt in _TIME_FORMATS.items():
                if fmt == name + time_name:
                    pattern = date_fmt + time_fmt
        if pattern is not None and (parsed := _parse(value, pattern)) is not None:
            found.append(parsed)
    for text in strings:
        parsed = _literal(text)
        if parsed is not None:
            found.append(parsed)
    return found


def _ends(end):
    """반열린 구간 끝 to를 SQL이 적었을 법한 모양들: to, 전날, 전날 23:59:59."""
    end = period_start(end)
    day_before = end - timedelta(days=1)
    return {end, day_before, day_before.replace(hour=23, minute=59, second=59)}


def _shown(values):
    texts = sorted(
        {v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat() for v in values}
    )
    return ", ".join(texts[:5]) + (" 외" if len(texts) > 5 else "")


def step_warnings(spec, observed_at):
    """닫힌 예시 SQL 단계 하나의 경고 목록. spec은 저장할 dict(별칭 키)다."""
    warnings = []
    sql = spec["sql"]
    period = spec.get("period")
    if period:
        label = f"{period['from']}~{period['to']}"
        end = period_start(period["to"])
        observed = datetime(*date.fromisoformat(observed_at).timetuple()[:3])
        if end > observed:
            warnings.append(
                {
                    "code": "CLOSED_PERIOD_NOT_ENDED",
                    "message": f"닫힌 예시인데 기간 끝({period['to']})이 실행일({observed_at}) "
                    "뒤입니다. 아직 데이터가 더 들어올 수 있습니다",
                }
            )
        candidates = sql_dates(sql)
        start = period_start(period["from"])
        # 시각 없는 시작은 그날 0시 후보와 같다(sql_dates가 날짜를 0시로 읽는다).
        if start not in candidates or not (_ends(period["to"]) & set(candidates)):
            seen = f" SQL에 보인 날짜: {_shown(candidates)}." if candidates else ""
            warnings.append(
                {
                    "code": "PERIOD_NOT_IN_SQL",
                    "message": f"적은 기간({label})을 SQL에서 찾지 못했습니다.{seen} 기간이나 "
                    "SQL을 검토해 주세요. 날짜를 숫자나 다른 형식으로 썼다면 무시해도 됩니다",
                }
            )
    if NOW_FUNCTIONS.search(_code(sql)[0]):
        warnings.append(
            {
                "code": "CLOSED_USES_NOW",
                "message": "닫힌 예시인데 SQL이 현재 시각을 써서 실행할 때마다 결과가 바뀔 수 "
                "있습니다",
            }
        )
    return warnings


def attach_warnings(examples, first_no):
    """저장할 예시 dict에 warnings를 붙이고 응답에 더할 값을 돌려준다(닫힌 예시가 있을 때만)."""
    listed = []
    for number, example in enumerate(examples, first_no):
        if not example.get("closed"):
            # 닫히지 않은 예시는 이전 판과 같은 모양으로 저장한다(closed 생략 = false).
            example.pop("closed", None)
            example.pop("warnings", None)
            continue
        own = []
        for spec in example["replay"]["steps"]:
            if spec["kind"] == "source_sql":
                for warning in step_warnings(spec, example["observedAt"]):
                    own.append({"step": spec["step"], **warning})
        example["warnings"] = own
        listed.extend({"exampleNo": number, **warning} for warning in own)
    if not any(example.get("closed") for example in examples):
        # 닫힌 예시가 없으면 응답을 이전과 같게 둔다.
        return {}
    return {"warnings": listed[:20], "warningCount": len(listed)}
