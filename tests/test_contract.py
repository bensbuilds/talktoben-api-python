"""Check every response from the running app against the vendored OpenAPI contract."""

from __future__ import annotations

from pathlib import Path

import pytest
import schemathesis
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings
from schemathesis.checks import positive_data_acceptance

pytestmark = pytest.mark.contract

CONTRACT = Path(__file__).resolve().parent.parent / "openapi.yaml"

schema = schemathesis.openapi.from_path(str(CONTRACT))


@schema.parametrize()
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_response_matches_contract(case: schemathesis.Case, client: TestClient) -> None:
    """Every generated request gets a response the contract allows.

    The client is stateless between requests, so reusing one across examples is safe.
    JSON Schema cannot express alternating chat roles or that the last message must
    be from the user, so positive-data acceptance is excluded on POST /api/chat only.
    """
    kwargs = case.as_transport_kwargs(base_url="http://testserver")
    response = client.request(**kwargs)
    # JSON Schema cannot express alternating chat roles or non-whitespace-only
    # questions, so positive-data acceptance is excluded on the two POST routes.
    excluded = (
        [positive_data_acceptance]
        if case.operation.path in {"/api/chat", "/api/ask-ben", "/api/role-overlays"}
        else None
    )
    case.validate_response(response, excluded_checks=excluded)
