"""Chỉ mục keyframe MP4 đọc từ hộp moov phải khớp ffprobe (đọc cả file) – kể cả B-frame (ctts) và edit list."""
import shutil
import subprocess

import pytest

from tvsvc import keyframes as kf

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="cần ffmpeg")


@pytest.mark.parametrize("faststart", [False, True])
@pytest.mark.parametrize("bframes", [0, 3])
def test_mp4_keyframes_match_ffprobe(tmp_path, faststart, bframes):
    p = str(tmp_path / "v.mp4")
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-t", "21",
           "-c:v", "libx264", "-preset", "ultrafast", "-bf", str(bframes), "-g", "50", "-keyint_min", "10",
           "-sc_threshold", "0", "-pix_fmt", "yuv420p"] + (["-movflags", "+faststart"] if faststart else []) + [p]
    subprocess.run(cmd, check=True)
    got = kf.mp4_keyframes(p)
    want = kf.ffprobe_keyframes(p)
    assert got and len(got) == len(want) >= 8
    assert max(abs(a - b) for a, b in zip(got, want)) < 1e-3
    assert kf.keyframes(p)[0] == "stss"


def test_mp4_broken_falls_back(tmp_path):
    p = tmp_path / "x.mp4"
    p.write_bytes(b"\x00\x00\x00\x08junk" * 4)
    assert kf.mp4_keyframes(str(p)) is None
