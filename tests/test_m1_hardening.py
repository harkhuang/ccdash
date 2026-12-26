"""M1 V1.1 发布硬化回归：默认权限与 Web 写令牌不暴露。"""

from fastapi.testclient import TestClient

from ccdash.core.service import CCDashService
from ccdash.web.api import create_app

from conftest import DummyTmux


def test_bootstrap_does_not_expose_write_token(isolated_config):
    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    app = create_app(isolated_config, service=svc, write_token="secret-token")
    client = TestClient(app)
    boot = client.get("/api/bootstrap").json()
    assert "write_token" not in boot


def test_web_write_token_injected_into_html_not_json(isolated_config, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><head></head><body>ok</body></html>", encoding="utf-8")
    svc = CCDashService(isolated_config, proc_scanner=lambda: [], tmux_controller=DummyTmux())
    app = create_app(isolated_config, service=svc, static_dir=dist, write_token="secret-token")
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'name="ccdash-write-token"' in resp.text
    assert "secret-token" in resp.text
