"""Publish the Chromium resolver shared by browser preparation and the runners."""

from pathlib import Path

from infrastructure.utils.files import save_text


CHROMIUM_RESOLVER = "frontend/scripts/resolve-chromium.mjs"


def publish_chromium_resolver(output: Path) -> None:
    source = Path(__file__).with_name("resolve-chromium.mjs").read_text(encoding="utf-8")
    save_text(output / CHROMIUM_RESOLVER, source)
