"""The OpenAPI document is served to signed-in callers only."""

from httpx import AsyncClient

from tests.conftest import ClientFor, MakeUser
from tests.test_api_keys import new_key

URL = "/api/v1/openapi.json"


async def test_anonymous_gets_the_usual_401(api_client: AsyncClient) -> None:
    response = await api_client.get(URL)
    assert response.status_code == 401
    assert response.json() == (await api_client.get("/api/v1/auth/me")).json()
    for page in ("/docs", "/redoc"):
        response = await api_client.get(page)
        assert response.status_code == 200 and URL in response.text


async def test_a_session_and_a_key_get_the_document(
    api_client: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    user = await make_user()
    client = await client_for(user)
    response = await client.get(URL)
    assert response.status_code == 200 and response.json()["paths"]
    key = (await new_key(client))["key"]
    api_client.cookies.clear()
    response = await api_client.get(URL, headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200 and response.json()["paths"]
