"""Request correlation and an early body-size guard."""
from uuid import uuid4

from fastapi.responses import JSONResponse


async def request_context(request, forward):
    request.state.request_id = uuid4().hex
    response = await forward(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    return response


async def limit_body(request, forward):
    length = request.headers.get("Content-Length")
    if length and (not length.isdecimal() or len(length) > 9 or int(length) > 5_000_000):
        return JSONResponse({"code": "body_limit", "detail": "Maximum request body is 5 MB."}, status_code=413)
    return await forward(request)
