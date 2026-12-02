"""Check every response from the running app against the vendored OpenAPI contract.

Report-only for now: CI runs these with `-m contract`, and the job is allowed to fail
while the known drift is being fixed. The default test run deselects them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import schemathesis
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings

pytestmark = pytest.mark.contract

CONTRACT = Path(__file__).resolve().parent.parent / "openapi.yaml"

schema = schemathesis.openapi.from_path(str(CONTRACT))


@schema.parametrize()
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_response_matches_contract(case: schemathesis.Case, client: TestClient) -> None:
    """Every generated request gets a response the contract allows.

    The client is stateless between requests, so reusing one across examples is safe.
    """
    kwargs = case.as_transport_kwargs(base_url="http://testserver")
    response = client.request(**kwargs)
    case.validate_response(response)
