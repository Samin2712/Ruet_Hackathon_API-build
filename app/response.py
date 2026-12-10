from dataclasses import dataclass
import json

from fastapi import Response


@dataclass(frozen=True)
class Reply:
    status: int
    decision: str | None
    wire: bytes

    def http(self):
        return Response(
            content=self.wire, status_code=self.status, media_type="application/json"
        )


def reply(status, body):
    return Reply(
        status,
        body.get("decision"),
        json.dumps(
            body, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        ).encode("ascii"),
    )


def error(status, code):
    return reply(status, {"error": code})


ACK = reply(
    200,
    {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
)
COMPILE_FAILED = error(422, "COMPILATION_FAILED")
STALE = error(409, "STALE_SEQ")
MISMATCH = error(409, "PAYLOAD_MISMATCH")
