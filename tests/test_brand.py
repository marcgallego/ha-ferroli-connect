"""The integration ships its own icon (custom_components/<domain>/brand/)."""

from pathlib import Path

from homeassistant.setup import async_setup_component

BRAND = Path(__file__).parent.parent / "custom_components" / "ferroli_connect" / "brand"


async def test_brand_icons_served(hass, hass_client):
    assert await async_setup_component(hass, "brands", {})
    client = await hass_client()
    for image in ("icon.png", "icon@2x.png", "dark_icon.png", "logo.png"):
        resp = await client.get(f"/api/brands/integration/ferroli_connect/{image}")
        assert resp.status == 200, image
        body = await resp.read()
        expected = "icon.png" if image == "logo.png" else image  # logo falls back to icon
        assert body == (BRAND / expected).read_bytes()
