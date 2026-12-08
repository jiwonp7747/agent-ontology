"""관계 연결 속성 짝(복합 참조 키) 처리. 단일 키 관계는 기존 VIA_PROPERTY_ID 그대로다.

저장 형식: link["via_keys"] = [{"via": source 속성 id, "target": 대상 속성 id}, ...]
(2쌍 이상일 때만, 그 밖은 None). link["via_property_id"]는 항상 첫 연결 속성이다
(이 값만 읽는 코드가 깨지지 않게).

짝의 대상 속성 묶음은 두 경우를 받는다(AGENT-359, D2):
- 대상 타입 PK 전체(AGENT-346, 복합 PK 대상)
- 대상 PK 전체를 포함하는 열 묶음(AGENT-354, 대상의 UNIQUE 묶음을 참조하는 외래키.
  예: ORDER_RULE(ORDER_REF, CUSTOMER_REF) → ORDER_INFO(RAWID, CUSTOMER_REF), 대상 PK는 RAWID)
조인은 두 경우 모두 모든 짝을 AND로 건다. 짝 개수 상한은 두지 않는다(PK 개수 상한 제거와 같은 기준).
"""

from collections import defaultdict
from typing import Any

# 대상 PK 전체만 짝지은 관계와, PK에 열을 더한 UNIQUE 묶음을 참조하는 관계를 응답에서 구분한다.
PRIMARY_KEY = "primaryKey"
UNIQUE_KEY = "uniqueKey"


def stored_pairs(link: dict[str, Any]) -> list[tuple[str, str]]:
    return [(k["via"], k["target"]) for k in (link.get("via_keys") or [])]


def via_ids(link: dict[str, Any]) -> list[str]:
    """source 타입 쪽 연결 속성 id 전부(첫 번째가 via_property_id)."""
    pairs = stored_pairs(link)
    return [via for via, _ in pairs] if pairs else [link["via_property_id"]]


def target_ids(link: dict[str, Any]) -> list[str]:
    """짝의 대상 속성 id(단일 키 관계는 빈 목록: 대상의 유일한 PK가 암묵 대상이다)."""
    return [target for _, target in stored_pairs(link)]


def pairs_for(link: dict[str, Any], target_pks: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(source 연결 속성 id, 대상 속성 id) 짝. 단일 키 관계는 대상의 유일한 PK와 짝짓는다."""
    pairs = stored_pairs(link)
    if pairs:
        return pairs
    return [(link["via_property_id"], target_pks[0]["id"])] if len(target_pks) == 1 else []


def pair_targets_problem(targets: list[str], pk_ids: set[str]) -> str | None:
    """짝의 대상 속성 묶음이 받을 수 있는 모양인지. 문제가 있으면 이유 문장, 없으면 None."""
    if len(set(targets)) != len(targets):
        return "같은 대상 속성이 두 번 있습니다"
    if not pk_ids <= set(targets):
        return (
            f"대상 타입의 PK 속성 전체(PK {len(pk_ids)}개)를 포함해야 합니다"
            "(PK에 더한 열은 대상의 UNIQUE 묶음으로 봅니다)"
        )
    return None


def referenced_key(targets: list[dict[str, Any]]) -> str:
    """짝의 대상이 모두 PK면 primaryKey, PK 밖 열이 섞이면 uniqueKey."""
    return PRIMARY_KEY if all(t["is_primary_key"] for t in targets) else UNIQUE_KEY


def apply_join_keys(link: dict[str, Any], keys: list[tuple[str, str]]) -> None:
    """join_keys(해석된 id 짝)를 link 레코드에 반영한다. 한 쌍이면 단일 키 형식으로 저장한다."""
    link["via_property_id"] = keys[0][0]
    link["via_keys"] = [{"via": v, "target": t} for v, t in keys] if len(keys) > 1 else None


# 원본이 Oracle일 때 선언된 외래키와 짝을 대조한다(선택 검증, AGENT-359).
# 같은 source 열 묶음을 같은 대상 테이블의 다른 열로 잇는 활성 FK가 있을 때만 모순으로 본다.
REFERENCE_SQL = """
SELECT fk.CONSTRAINT_NAME, pair.COLUMN_NAME SOURCE_COLUMN, key_col.COLUMN_NAME TARGET_COLUMN,
       COUNT(*) OVER (PARTITION BY fk.OWNER, fk.CONSTRAINT_NAME) KEY_COUNT
FROM ALL_CONSTRAINTS fk
JOIN ALL_CONSTRAINTS ref
  ON ref.OWNER=fk.R_OWNER AND ref.CONSTRAINT_NAME=fk.R_CONSTRAINT_NAME
JOIN ALL_CONS_COLUMNS pair
  ON pair.OWNER=fk.OWNER AND pair.CONSTRAINT_NAME=fk.CONSTRAINT_NAME
JOIN ALL_CONS_COLUMNS key_col
  ON key_col.OWNER=ref.OWNER AND key_col.CONSTRAINT_NAME=ref.CONSTRAINT_NAME
 AND key_col.POSITION=pair.POSITION
WHERE fk.CONSTRAINT_TYPE='R' AND ref.CONSTRAINT_TYPE IN ('P','U')
  AND fk.STATUS='ENABLED' AND ref.STATUS='ENABLED'
  AND fk.OWNER=:source_owner AND fk.TABLE_NAME=:source_table
  AND ref.OWNER=:target_owner AND ref.TABLE_NAME=:target_table
ORDER BY fk.CONSTRAINT_NAME, pair.POSITION
""".strip()
REFERENCE_MAX_ROWS = 500


def contradicting_constraint(
    rows: list[dict[str, Any]], physical_pairs: list[tuple[str, str]]
) -> str | None:
    """짝과 모순되는 FK 이름. 같은 source 열 묶음을 다른 대상 열로 잇는 완전한 FK만 모순이다.

    FK가 없거나 다른 source 열 묶음의 FK뿐이면 판단하지 않는다(선언되지 않은 관계도 있다).
    행 수 상한으로 일부 열만 읽힌 FK(KEY_COUNT와 읽은 열 수가 다름)는 판단에 쓰지 않는다.
    """
    groups: dict[str, list[tuple[str, str]]] = defaultdict(list)
    counts: dict[str, int] = {}
    for row in rows:
        row = {str(k).upper(): v for k, v in row.items()}
        name = row["CONSTRAINT_NAME"]
        groups[name].append((row["SOURCE_COLUMN"], row["TARGET_COLUMN"]))
        counts[name] = int(row["KEY_COUNT"])
    ours = set(physical_pairs)
    sources = {source for source, _ in ours}
    for name, pairs in groups.items():
        if len(pairs) != counts[name]:
            continue
        if {source for source, _ in pairs} == sources and set(pairs) != ours:
            return name
    return None
