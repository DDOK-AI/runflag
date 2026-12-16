import io, gzip, json, zlib
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from .teams import Problem
MAX_BODY = 32 * 1024 * 1024

def body_data(raw, content_type, encoding, *, telemetry=False):
    if len(raw) > MAX_BODY:
        raise Problem(413, "요청이 32 MiB를 초과합니다.")
    if encoding and encoding.lower() != "identity":
        if encoding.lower() != "gzip":
            raise Problem(415, "gzip 압축만 지원합니다.")
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as file:
                raw = file.read(MAX_BODY + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise ValueError("gzip 데이터를 읽을 수 없습니다.") from exc
        if len(raw) > MAX_BODY:
            raise Problem(413, "압축 해제된 요청이 32 MiB를 초과합니다.")
    media = content_type.split(";")[0].lower().strip()
    if telemetry and media == "application/x-protobuf":
        try:
            message = ExportTraceServiceRequest.FromString(raw)
        except DecodeError as exc:
            raise ValueError("올바르지 않은 OTLP protobuf입니다.") from exc
        return MessageToDict(message, use_integers_for_enums=True)
    if media != "application/json":
        raise Problem(415, "지원하지 않는 Content-Type입니다.")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("JSON 본문을 읽을 수 없습니다.") from exc
    if not isinstance(body, dict):
        raise Problem(400, "JSON 객체가 필요합니다.")
    return body


