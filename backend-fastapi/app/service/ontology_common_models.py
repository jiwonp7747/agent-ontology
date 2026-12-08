"""공개 입력 계약의 공통 모델(camelCase 별칭, 알 수 없는 필드 거절)."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

Text = Annotated[str, Field(max_length=10000)]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]

# 관리 화면이 마크다운으로 보여 주는 긴 글 필드의 도구 설명에 붙인다(입력 형식은 그대로 문자열).
MARKDOWN_NOTE = (
    "사용자가 화면에서 읽는 글이므로 마크다운으로 구조를 나눠 쓴다"
    "(제목·목록·표·코드, 한 줄로 이어 쓰지 않는다)."
)


class DefinitionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)
