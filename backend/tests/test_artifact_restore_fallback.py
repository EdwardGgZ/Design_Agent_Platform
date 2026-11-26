"""MinIO 产物恢复：已注册技能类型不再走 workspace.tar.gz 老格式回退。

回退判定改为查 SKILL_ARCHIVER_MAP，新增技能类型（如存量页面编辑）自动
视为「已知」，无需再维护一份硬编码名单。
"""

from __future__ import annotations

import pytest

from app.pool import agent as pod_agent


class _FakeS3Error(Exception):
    pass


class _RecordingMinio:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def get_object(self, bucket, key):
        self.keys.append(key)
        raise _FakeS3Error("not found")


@pytest.mark.parametrize(
    "session_type",
    ["design-taste-frontend", "design-taste-frontend-edit", "drawio-skill"],
)
async def test_known_type_does_not_fall_back(monkeypatch, tmp_path, session_type):
    client = _RecordingMinio()
    monkeypatch.setattr(pod_agent, "_get_minio", lambda: client)
    monkeypatch.setattr(pod_agent, "S3Error", _FakeS3Error)

    restored = await pod_agent._restore_from_minio(
        "sid-1", "test-user", session_type, tmp_path,
    )

    assert restored is False
    # 主路径按该类型的 ARCHIVE_NAME 试一次即可，不再请求 legacy 存档
    assert len(client.keys) == 1
    assert "workspace.tar.gz" not in client.keys[0]


async def test_unknown_type_falls_back_to_legacy_archive(monkeypatch, tmp_path):
    client = _RecordingMinio()
    monkeypatch.setattr(pod_agent, "_get_minio", lambda: client)
    monkeypatch.setattr(pod_agent, "S3Error", _FakeS3Error)

    restored = await pod_agent._restore_from_minio(
        "sid-1", "test-user", "minimax-h3-prompt-writing", tmp_path,
    )

    assert restored is False
    assert len(client.keys) == 2
    assert "workspace.tar.gz" in client.keys[1]
