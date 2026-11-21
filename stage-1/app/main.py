import os
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

app = FastAPI()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    return JSONResponse({"error": {"code": "internal", "message": "internal error"}}, status_code=500)


@app.post("/_test/reset")
async def reset():
    return Response(status_code=204)
