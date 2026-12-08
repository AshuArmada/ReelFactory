import sys
from types import SimpleNamespace

import pytest

from reelfactory import voice


def test_edge_403_explains_required_client_upgrade(monkeypatch, tmp_path):
    class HandshakeError(Exception):
        status = 403

    class Communicate:
        async def stream(self):
            yield {"type": "audio", "data": b"partial"}
            raise HandshakeError("Invalid response status")

    fake_edge_tts = SimpleNamespace(Communicate=lambda *args, **kwargs: Communicate())
    monkeypatch.setitem(sys.modules, "edge_tts", fake_edge_tts)

    with pytest.raises(voice.TTSError, match="Sec-MS-GEC v2 token") as error:
        voice._edge(["Test."], "hi-IN-MadhurNeural", "+0%", tmp_path)

    assert "edge-tts>=7.4.2" in str(error.value)
