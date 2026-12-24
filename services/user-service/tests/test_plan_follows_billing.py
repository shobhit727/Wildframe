"""The plan belongs to billing-service: user-service neither changes nor reports one."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas import UserProfileCompleteResponse


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/v1/subscriptions/{user_id}/upgrade?new_tier=premium"),
        ("GET", "/api/v1/subscriptions/{user_id}"),
    ],
)
def test_there_is_no_plan_route(method, path):
    client = TestClient(app, base_url="http://localhost")

    assert client.request(method, path.format(user_id=uuid4())).status_code == 404


def test_profile_reports_no_plan():
    assert "subscription" not in UserProfileCompleteResponse.model_fields
