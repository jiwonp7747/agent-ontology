"""MCP 세션 관리자 앞의 인증·요청 크기 경계."""

from fastapi import HTTPException
from starlette.requests import Request

from app.service.ontology_definition_access import definition_actor


def mcp_transport(manager):
    async def handle(scope, receive, send):
        from starlette.responses import JSONResponse

        try:
            definition_actor()
        except HTTPException as error:
            await JSONResponse(
                {"code": error.status_code, "message": error.detail}, status_code=error.status_code
            )(scope, receive, send)
            return
        chunks, size = [], 0
        request = Request(scope, receive)
        async for chunk in request.stream():
            size += len(chunk)
            if size > 2 * 1048576:
                message = (
                    "요청은 2 MiB 이하여야 합니다. CQ 방법 예시가 크면 "
                    "관찰을 건수와 대표 행 몇 개로 요약해 주세요"
                )
                await JSONResponse({"code": 413, "message": message}, status_code=413)(
                    scope, receive, send
                )
                return
            chunks.append(chunk)
        body = b"".join(chunks)
        delivered = False

        async def receive_body():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await manager.handle_request(scope, receive_body, send)

    return handle
