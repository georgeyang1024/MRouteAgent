"""serve_server：把 serve 的启动步骤装进一个还没启动的 uvicorn.Server，
给桌面版第⑤步自带服务在自己的进程里跑（ADR 0065 修订）。"""

import pytest

from mrouteagent.cli import serve_server


@pytest.fixture(autouse=True)
def quiet_bootstrap(monkeypatch):
    """测试里不去碰真的家目录（种子）和语音模型（下载）。"""
    monkeypatch.setattr("mrouteagent.cli.seed_once", lambda db, **kw: {})
    monkeypatch.setattr("mrouteagent.asr.Engine.start_download", lambda self: False)


def test_the_server_is_built_for_the_loopback_and_the_asked_port(tmp_path):
    server = serve_server(data_dir=tmp_path, port=8799)
    assert server.config.host == "127.0.0.1" and server.config.port == 8799
    assert server.config.log_config["handlers"]["file"]["filename"].endswith("serve.log")


def test_a_new_data_dir_gets_the_token_file_and_a_private_log(tmp_path):
    """与命令行的 serve 相同：新库自动建 `default` 令牌并写进令牌文件，桌面
    窗口接着就能自动登录（ADR 0065）；serve.log 先按权限 600 建好。"""
    import os
    import stat

    serve_server(data_dir=tmp_path, port=8799)
    token = (tmp_path / "token").read_text().strip()
    assert token  # written, not printed: the desktop window reads the file
    assert stat.S_IMODE(os.stat(tmp_path / "serve.log").st_mode) == 0o600 or os.name == "nt"
