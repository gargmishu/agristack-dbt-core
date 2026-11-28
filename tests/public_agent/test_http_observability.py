"""Unit tests for HTTP Prometheus metrics registry and OpenAPI metadata builders."""

from http import HTTPStatus

from src.public_agent.http_observability import (
    OPENAPI_TAGS_METADATA,
    WHATSAPP_OPENAPI_EXAMPLE,
    PrometheusMetricsRegistry,
    build_request_body_openapi_extra,
)


def test_prometheus_metrics_registry_records_requests_and_webhook_latency() -> None:
    """Verifies HTTP counters and webhook latency histograms render in Prometheus 0.0.4 format."""
    registry = PrometheusMetricsRegistry()
    registry.record_http_request(
        method="post",
        route_label="/v1/webhooks/whatsapp",
        status_code=int(HTTPStatus.OK),
        duration_seconds=0.02,
    )
    rendered = registry.render_prometheus_text()
    assert (
        'agristack_http_requests_total{method="POST",path="/v1/webhooks/whatsapp",status="200"} 1'
        in rendered
    )
    assert 'agristack_webhook_latency_seconds_count{endpoint="/v1/webhooks/whatsapp"} 1' in rendered


def test_openapi_request_body_extra_wraps_schema_and_example() -> None:
    """Verifies OpenAPI extra wrapper embeds schema and Swagger example under application/json."""
    extra = build_request_body_openapi_extra({"type": "object"}, WHATSAPP_OPENAPI_EXAMPLE)
    assert extra["requestBody"]["required"] is True
    assert (
        extra["requestBody"]["content"]["application/json"]["example"] == WHATSAPP_OPENAPI_EXAMPLE
    )
    assert len(OPENAPI_TAGS_METADATA) > 0
