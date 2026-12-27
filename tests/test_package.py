"""The page's copy of the rules core: the same release as the server's, and served as
WebAssembly (ADR 0022)."""

import json
import re
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

from crapless.server import app as server

ROOT = Path(__file__).parent.parent
RELEASE = re.compile(r"github\.com/djwirz/rules-core/releases/download/(v[\d.]+)/")


def test_the_page_and_the_server_use_one_release() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    wheels = [source["url"] for source in project["tool"]["uv"]["sources"]["crapless-core"]]
    package = json.loads((ROOT / "web" / "package.json").read_text())
    urls = [*wheels, package["dependencies"]["crapless-core"]]
    tags = [RELEASE.search(url) for url in urls]
    assert len(urls) == 4 and all(tags), urls
    assert len({tag.group(1) for tag in tags if tag}) == 1, urls


def test_webassembly_is_served_as_webassembly(tmp_path: Path) -> None:
    # A browser refuses to compile it as it arrives under any other type.
    (tmp_path / "core.wasm").write_bytes(b"\0asm\1\0\0\0")
    with TestClient(server.create_app(static=tmp_path)) as client:
        response = client.get("/core.wasm")
    assert response.headers["content-type"] == "application/wasm"
