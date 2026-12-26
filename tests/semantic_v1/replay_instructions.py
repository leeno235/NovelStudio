"""离线核对旧请求时复原已知的通用指令版本，仍由工作台重建并逐项核对资料。"""
from contextlib import contextmanager
from hashlib import sha256
from unittest.mock import patch

from backend.app import dialogue_model as dm


# 2026-12-24 的通用指令，未要求多项结果逐项填写作用对象。不包含题面或答案。
_PREVIOUS = {
    "0aa6a0fa7e003b8a3c2bd7bc9fdf25f105bbc5aead3d0527d2e63be7c9d9940c",
    # 2026-12-25 逐项指定作用对象，尚未提议结构化结果。
    "a0352972bb12cc65950a4b7743cf35ba8f9d07e9e364f0a042c7dc841de1ae08",
    # 首次接入独立作用内容，尚未逐项复核连续引文。
    "919e37e77e15de1acdc80fd0daffac698796f8e723c2cdfc74cb3417a8f23920",
    # 增加单项多目标说明前的完整规划指令。
    "cb7c9172287ec5da36effd8e960f88cb9593c840b2740570edb02c43ec6a7f97",
    # 分开作者答复与参考设定前的完整规划指令，仅供本地回放。
    "ae79d193bb77a5ff55816e13ac4d97c16bd458490957485a5824f05c64073869",
}


@contextmanager
def replay_instructions(recorded):
    prefix, sep, _ = recorded.rpartition("\n")
    if not sep or (prefix != dm.INSTRUCTIONS and sha256(prefix.encode()).hexdigest() not in _PREVIOUS):
        raise ValueError("未识别历史规划指令，请先复核输入。")
    with patch.object(dm, "INSTRUCTIONS", prefix):
        yield
